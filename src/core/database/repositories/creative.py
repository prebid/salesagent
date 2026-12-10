"""Creative repository — tenant-scoped data access for creatives and assignments.

Core invariant: every query includes tenant_id in the WHERE clause. The tenant_id
is set at construction time and injected into all queries automatically.

"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, NamedTuple

from adcp.types import CreativeAssignment as LibraryCreativeAssignment
from adcp.types import PlacementReference as LibraryPlacementReference
from pydantic import ValidationError
from sqlalchemy import SQLColumnExpression, case, func, or_, select
from sqlalchemy.orm import Session, attributes

from src.core.creative_assignment_inputs import PackageCreativeInputs
from src.core.database.mapping.creative import CREATIVE_MAPPER
from src.core.database.models import (
    Creative,
    CreativeAssignment,
    CreativeReview,
    Principal,
    Product,
)
from src.core.database.repositories.base import Repository
from src.core.database.repositories.effects import SessionEffectsMixin
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPPersistedStateError, first_validation_error_field
from src.core.operator_errors import CreativeNotFound
from src.core.schemas import (
    CreativeFormatIdentity,
    CreativeStatus,
    FormatKey,
)
from src.core.validation_helpers import refuse_unsupported_assignment_terms

logger = logging.getLogger(__name__)

#: The one status an unfiltered read excludes, READ OFF the pinned enum rather than spelled
#: here: core/creative-filters.json says archived creatives are excluded by default, and
#: enums/creative-status.json is where the value lives.
ARCHIVED_STATUS = CreativeStatus.archived.value

#: The statuses of a creative cleared to serve: what the approval gate requires, what a created
#: buy's status reads, what the sync trafficking gate admits and what the push to the ad server
#: accepts. ``approved`` is read off the pinned enum (enums/creative-status.json: "eligible for
#: delivery"). ``active`` is not a pinned creative status and no writer in src/ sets it; it is
#: kept so the approval gate's answer is unchanged.
CLEARED_TO_SERVE = frozenset({CreativeStatus.approved.value, "active"})


class CreativeListResult(NamedTuple):
    """Result of a paginated creative listing query."""

    creatives: list[Creative]
    total_count: int


#: THE ONE mapping from a format identity to the four columns that store it, under the name
#: this module's callers already know it by. The implementation moved onto the creative
#: mapper, which is the layer that owns the translation between a creative asset and its row
#: and which cannot be defined while a column of that row is unaccounted for --
#: :meth:`CreativeMapper.identity_columns` carries the reasoning. Nothing about the mapping
#: changed; this is the same function reached through its new owner.
_identity_columns = CREATIVE_MAPPER.identity_columns


def _assignment_count_of(creative: type[Creative]) -> SQLColumnExpression[int]:
    """A creative's active package-assignment count, as a correlated subquery.

    ``assignment_count`` is the last member of enums/creative-sort-field.json, and it is
    not a column: it is the size of the creative's assignment set. A subquery keeps it
    orderable without a GROUP BY that would change what the surrounding SELECT returns.
    """
    return (
        select(func.count())
        .select_from(CreativeAssignment)
        .where(
            CreativeAssignment.tenant_id == creative.tenant_id,
            CreativeAssignment.creative_id == creative.creative_id,
        )
        .scalar_subquery()
    )


class CreativeRepository(SessionEffectsMixin, Repository):
    """Tenant-scoped data access for Creative.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation.

    Write methods add objects to the session but never commit — the caller
    or Unit of Work handles commit/rollback at the boundary.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = CreativeNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Single Creative lookups
    # ------------------------------------------------------------------

    def get_by_id(self, creative_id: str, principal_id: str, *, lock: bool = False) -> Creative | None:
        """Get a creative by its ID and principal within the tenant.

        With *lock*, the row is read ``FOR UPDATE``: another writer of it waits until this
        unit ends, and this read waits for one that holds it, then sees what it committed.
        """
        stmt = select(Creative).where(
            Creative.tenant_id == self._tenant_id,
            Creative.principal_id == principal_id,
            Creative.creative_id == creative_id,
        )
        return self._session.scalars(stmt.with_for_update() if lock else stmt).first()

    def get_by_ids(self, creative_ids: list[str], principal_id: str) -> list[Creative]:
        """Get multiple creatives by their IDs for a principal within the tenant.

        The creatives PK is composite (creative_id, tenant_id, principal_id) —
        buyer-path bulk loads must match the full key so another principal's
        creative resolves to "not found" instead of passing existence gates
        (and then violating the composite FK on assignment insert).
        """
        if not creative_ids:
            return []
        return list(
            self._session.scalars(
                select(Creative).where(
                    Creative.tenant_id == self._tenant_id,
                    Creative.principal_id == principal_id,
                    Creative.creative_id.in_(creative_ids),
                )
            ).all()
        )

    def uncleared_ids(self, creative_ids: list[str], principal_id: str) -> list[str]:
        """Of *creative_ids*, the ones with no creative of *principal_id* cleared to serve.

        The principal-scoped, by-id form of the approval gate's question, for a buy whose
        assignments are about to be written. ``get_by_ids`` matches the full key
        ``(creative_id, tenant_id, principal_id)``, so another principal's creative with the
        same id is never read. An id with no row is not cleared. Each id is reported once,
        in the order given.
        """
        cleared = {c.creative_id for c in self.get_by_ids(creative_ids, principal_id) if c.status in CLEARED_TO_SERVE}
        return [cid for cid in dict.fromkeys(creative_ids) if cid not in cleared]

    # ------------------------------------------------------------------
    # List queries
    # ------------------------------------------------------------------

    def get_by_principal(
        self,
        principal_id: str,
        *,
        statuses: list[str] | None = None,
        tags: list[str] | None = None,
        tags_any: list[str] | None = None,
        has_variables: bool | None = None,
        creative_ids: list[str] | None = None,
        format_ids: list[FormatKey] | None = None,
        format_kinds: list[str] | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        search: str | None = None,
        media_buy_ids: list[str] | None = None,
        concept_ids: list[str] | None = None,
        sort_by: str = "created_date",
        sort_order: str = "desc",
        offset: int = 0,
        limit: int = 50,
    ) -> CreativeListResult:
        """Get creatives for a principal with filtering, sorting, and pagination.

        Returns a CreativeListResult with the matching creatives and total count.

        ``statuses`` is a LIST because that is what the filter is: AdCP.1
        core/creative-filters.json declares ``statuses`` (an array, minItems 1) and no
        singular sibling. It used to be a single ``status`` string, which silently
        answered a two-status request with a one-status query.

        ``format_ids`` carries ``FormatKey`` values — the pin's format_id is an object, so
        matching one member alone would return another agent's like-named format, and the key
        is what carries the canonicalization the comparison requires.

        ``format_kinds`` carries bare canonical kinds and is matched against the
        ``format_kind`` COLUMN, which is the identity — see the where-clause note below for
        why that is not the same thing as "the creatives that were synced canonically".
        """
        # Build base query - filter by tenant AND principal for security
        stmt = select(Creative).filter_by(
            tenant_id=self._tenant_id,
            principal_id=principal_id,
        )

        # Filter out creatives without valid assets (legacy data)
        stmt = stmt.where(Creative.data["assets"].isnot(None))

        # Apply media_buy_ids filter via join
        if media_buy_ids:
            stmt = stmt.join(
                CreativeAssignment,
                Creative.creative_id == CreativeAssignment.creative_id,
            ).where(CreativeAssignment.media_buy_id.in_(media_buy_ids))

        # core/creative-filters.json, on the filter object itself: "By default,
        # archived creatives are excluded from results. To include archived creatives,
        # explicitly filter by status='archived' or include 'archived' in the statuses
        # array." So an explicit list is honoured verbatim (naming `archived` is how a
        # buyer asks for it) and an absent one excludes the archived rows rather than
        # returning the whole table.
        if statuses:
            stmt = stmt.where(Creative.status.in_(statuses))
        else:
            stmt = stmt.where(Creative.status != ARCHIVED_STATUS)

        if creative_ids:
            stmt = stmt.where(Creative.creative_id.in_(creative_ids))

        if format_ids is not None:
            # One indexed IN over the stored comparison key. The caller hands the keys of the
            # stored references its filter names (``legacy_format_references``), each built by
            # the ONE key builder (``format_id_identity``), so an agent differing only in host
            # case, a default port, an IDN form or a trailing slash is the same agent here.
            # ``is not None`` and not truthiness: an EMPTY list is a filter that named no stored
            # reference, which matches nothing -- read as "no filter" it returned the library.
            stmt = stmt.where(Creative.legacy_format_key.in_(format_ids))

        if format_kinds:
            # The canonical kind is a COLUMN, so this is one IN over the stored identity --
            # not a projection repeated per row at read time. core/creative-filters.json:
            # "Filter by canonical format kinds. Returns creatives matching any supplied
            # kind", with ``format_ids`` beside it marked deprecated and pointing here.
            #
            # IT MATCHES BOTH ARMS, which is the whole point and is easy to get wrong. A
            # creative synced by a legacy ``format_id`` carries the kind that reference
            # PROJECTS to (``creative_identity_of`` runs the normative v1 -> v2 order and
            # ``_identity_columns`` stores the result), so a ``display_300x250`` creative
            # matches ``image`` even though its wire entry carries ``format_id`` and no
            # ``format_kind`` -- the wire picks one arm (``wire_format_kind``) and the
            # IDENTITY is what a filter keys on. Narrowing this to canonically-synced rows
            # would make ``format_kind`` an arm marker, which is the inversion this column
            # exists to remove.
            #
            # A row whose projection did not resolve holds NULL here and therefore matches
            # nothing, which is the sixth normative step's fail-closed behaviour arriving
            # for free: ``IN`` is NULL for a NULL left side, and a creative with no
            # canonical identity is not KNOWN to be any kind. Do not coalesce it to a
            # default -- that would answer with a fabricated identity.
            stmt = stmt.where(Creative.format_kind.in_(format_kinds))

        # v3.1 concept_ids filter: concepts group related creatives across sizes
        # and formats (e.g. Flashtalking concepts, Celtra campaign folders). The
        # concept identifier is stored on the creative's JSON data blob.
        if concept_ids:
            stmt = stmt.where(Creative.data["concept_id"].as_string().in_(concept_ids))

        # A tag is a TAG, not a name substring. core/creative-filters.json declares
        # `tags` ("all tags must match") and `tags_any` ("any tag must match") over the
        # creative's own tags, which this schema keeps on the JSON data blob (there is no
        # tags column) and which list_creatives reads back from `data["tags"]`. The
        # previous implementation matched `Creative.name.contains(tag)`, so a buyer
        # filtering on tag "q1" was answered with every creative whose NAME happened to
        # contain "q1" — a different question, and one `name_contains` already asks.
        #
        # `jsonb ? text` is true when the string is a top-level ARRAY ELEMENT (as well as
        # an object key), which is exactly the containment test a tag list needs.
        if tags:
            for tag in tags:
                stmt = stmt.where(func.jsonb_exists(Creative.data["tags"], tag))

        if tags_any:
            stmt = stmt.where(or_(*[func.jsonb_exists(Creative.data["tags"], tag) for tag in tags_any]))

        if has_variables is not None:
            # core/creative-filters.json: "When true, return only creatives with dynamic
            # variables (DCO). When false, return only static creatives." The variables
            # live on the same JSON blob the listing reads them back from, so the question
            # is whether that key holds a non-empty array.
            #
            # Written as a CASE rather than a conjunction, because both of the shortcuts
            # are wrong on real rows: jsonb_array_length raises on a value that is not an
            # array, and a NOT over a predicate that is NULL for an absent key is NULL, so
            # `has_variables: false` would return no static creative at all. The CASE gives
            # every row a number — zero when the key is absent or not an array — and both
            # directions of the filter then compare against it.
            variables_value = Creative.data["variables"]
            variable_count = case(
                (func.jsonb_typeof(variables_value) == "array", func.jsonb_array_length(variables_value)),
                else_=0,
            )
            stmt = stmt.where(variable_count > 0 if has_variables else variable_count == 0)

        if created_after:
            stmt = stmt.where(Creative.created_at >= created_after)

        if created_before:
            stmt = stmt.where(Creative.created_at <= created_before)

        if search:
            search_term = f"%{search}%"
            stmt = stmt.where(Creative.name.ilike(search_term))

        # Get total count before pagination
        total_count_result = self._session.scalar(select(func.count()).select_from(stmt.subquery()))
        total_count = int(total_count_result) if total_count_result is not None else 0

        # Apply sorting. The members are enums/creative-sort-field.json's:
        # created_date, updated_date, name, status, assignment_count.
        sort_column: SQLColumnExpression[Any]
        if sort_by == "name":
            sort_column = Creative.name
        elif sort_by == "status":
            sort_column = Creative.status
        elif sort_by == "updated_date":
            sort_column = Creative.updated_at
        elif sort_by == "assignment_count":
            sort_column = _assignment_count_of(Creative)
        else:
            sort_column = Creative.created_at

        if sort_order == "asc":
            stmt = stmt.order_by(sort_column.asc())
        else:
            stmt = stmt.order_by(sort_column.desc())

        # Apply pagination
        db_creatives = list(self._session.scalars(stmt.offset(offset).limit(limit)).all())

        return CreativeListResult(creatives=db_creatives, total_count=total_count)

    def assignments_by_creative(
        self, creative_ids: list[str], principal_id: str
    ) -> dict[str, list[CreativeAssignment]]:
        """The active package assignments of each named creative, keyed by creative_id.

        One query for the whole page rather than one per creative, and scoped by tenant AND
        principal like every other read here — an assignment names a media buy, so leaking
        one across principals would leak the other principal's buy ids.
        """
        if not creative_ids:
            return {}
        rows = self._session.scalars(
            select(CreativeAssignment).where(
                CreativeAssignment.tenant_id == self._tenant_id,
                CreativeAssignment.principal_id == principal_id,
                CreativeAssignment.creative_id.in_(creative_ids),
            )
        ).all()
        grouped: dict[str, list[CreativeAssignment]] = {}
        for row in rows:
            grouped.setdefault(row.creative_id, []).append(row)
        return grouped

    def legacy_format_references(self, principal_id: str) -> list[tuple[FormatKey, dict[str, Any]]]:
        """Each distinct legacy reference the principal's creatives retain, with its comparison key.

        The deprecated ``format_ids`` filter of ``list_creatives`` matches a creative by the
        canonical shape its reference normalizes to, which is not a column. The caller
        decides which of these references a filter names and hands their keys back to
        :meth:`get_by_principal`, so the page query stays one indexed ``IN``.
        """
        rows = self._session.execute(
            select(Creative.legacy_format_key, Creative.legacy_format_id)
            .filter_by(tenant_id=self._tenant_id, principal_id=principal_id)
            .where(Creative.legacy_format_key.isnot(None), Creative.legacy_format_id.isnot(None))
            .distinct()
        ).all()
        return [(FormatKey(key), document) for key, document in rows]

    def list_by_principal(self, principal_id: str) -> list[Creative]:
        """Get all creatives for a principal within the tenant (no pagination)."""
        return list(
            self._session.scalars(
                select(Creative).filter_by(
                    tenant_id=self._tenant_id,
                    principal_id=principal_id,
                )
            ).all()
        )

    # ------------------------------------------------------------------
    # Creative writes
    # ------------------------------------------------------------------

    def create(
        self,
        *,
        creative_id: str | None = None,
        name: str,
        identity: CreativeFormatIdentity,
        principal_id: str,
        # Must stay a member of the AdCP CreativeStatus enum: list_creatives parses this
        # value through the closed spec enum, so a non-member default (this was "pending")
        # is unreadable to the buyer-facing reader. Pinned by
        # tests/unit/test_architecture_creative_status_vocabulary.py.
        status: str = "pending_review",
        data: dict | None = None,
    ) -> Creative:
        """Create a new creative within this tenant.

        Generates a creative_id if not provided.
        Does NOT commit - the caller handles that.
        """
        db_creative = Creative(
            tenant_id=self._tenant_id,
            creative_id=creative_id or str(uuid.uuid4()),
            name=name,
            **_identity_columns(identity),
            principal_id=principal_id,
            status=status,
            created_at=datetime.now(UTC),
            data=data or {},
        )
        self._session.add(db_creative)
        self._session.flush()
        return db_creative

    def set_identity(self, creative: Creative, identity: CreativeFormatIdentity) -> None:
        """Replace a creative's stored format identity, all four columns together.

        The same mapping ``create`` uses, so an update cannot write a combination a create
        never would — which is what happened while the identity was three partial columns and
        each path assigned them itself.
        """
        for column, value in _identity_columns(identity).items():
            setattr(creative, column, value)

    def update_data(self, creative: Creative, data: dict) -> None:
        """Update the JSONB data field on a creative and flag it as modified."""
        creative.data = data
        attributes.flag_modified(creative, "data")

    def flush(self) -> None:
        """Flush pending changes to the database without committing."""
        self._session.flush()

    def commit(self) -> None:
        """Commit the current transaction."""
        self._session.commit()

    def create_review(self, review: CreativeReview) -> CreativeReview:
        """Persist a CreativeReview record within this tenant.

        The review.tenant_id must match the repository's tenant_id.
        Does NOT commit — the caller handles that.
        """
        if review.tenant_id != self._tenant_id:
            raise ValueError(
                f"Tenant mismatch: review.tenant_id={review.tenant_id!r} != repository tenant_id={self._tenant_id!r}"
            )
        self._session.add(review)
        return review

    def get_provenance_policies(self) -> list[dict]:
        """Get creative_policy dicts from products that require AI provenance.

        Returns list of creative_policy dicts where provenance_required is True.
        """
        tenant_products = self._session.scalars(select(Product).filter_by(tenant_id=self._tenant_id)).all()
        return [
            p.creative_policy
            for p in tenant_products
            if p.creative_policy and p.creative_policy.get("provenance_required")
        ]

    # ------------------------------------------------------------------
    # Cross-model lookups (shared by admin and _impl)
    # ------------------------------------------------------------------

    def get_principal_name(self, principal_id: str) -> str:
        """Look up principal name within the tenant, falling back to principal_id."""
        principal = self._session.scalars(
            select(Principal).filter_by(
                tenant_id=self._tenant_id,
                principal_id=principal_id,
            )
        ).first()
        return principal.name if principal else principal_id

    def get_prior_ai_review(self, creative_id: str) -> CreativeReview | None:
        """Get the most recent AI review for a creative within the tenant."""
        return self._session.scalars(
            select(CreativeReview)
            .filter_by(creative_id=creative_id, tenant_id=self._tenant_id, review_type="ai")
            .order_by(CreativeReview.reviewed_at.desc())
            .limit(1)
        ).first()

    # ------------------------------------------------------------------
    # Admin-specific lookups (no principal_id required)
    # Added for admin blueprint migration
    # ------------------------------------------------------------------

    def admin_get_by_id(self, creative_id: str) -> Creative | None:
        """Get a creative by its ID within the tenant (admin use — no principal filter)."""
        return self._session.scalars(
            select(Creative).where(
                Creative.tenant_id == self._tenant_id,
                Creative.creative_id == creative_id,
            )
        ).first()

    def admin_list_all(self) -> list[Creative]:
        """Get all creatives for the tenant ordered by status then date (admin use)."""
        return list(
            self._session.scalars(
                select(Creative)
                .filter_by(tenant_id=self._tenant_id)
                .order_by(Creative.status, Creative.created_at.desc())
            ).all()
        )

    def admin_get_by_ids(self, creative_ids: list[str]) -> list[Creative]:
        """Get multiple creatives by their IDs within the tenant (admin use)."""
        if not creative_ids:
            return []
        return list(
            self._session.scalars(
                select(Creative).where(
                    Creative.tenant_id == self._tenant_id,
                    Creative.creative_id.in_(creative_ids),
                )
            ).all()
        )


def assignment_terms_of(row: CreativeAssignment | LibraryCreativeAssignment) -> LibraryCreativeAssignment:
    """Detach effective terms without flattening publisher-scoped refs or sharing JSON values.

    Canonical refs take precedence; the pinned assignment requires nonempty route arrays.
    """
    if isinstance(row, LibraryCreativeAssignment):
        refuse_unsupported_assignment_terms((row,))
    try:
        return LibraryCreativeAssignment(
            creative_id=row.creative_id,
            weight=row.weight,
            placement_refs=deepcopy(row.placement_refs),
            placement_ids=None if row.placement_refs is not None else deepcopy(row.placement_ids),
        )
    except ValidationError as error:
        if isinstance(row, LibraryCreativeAssignment):
            raise
        raise AdCPPersistedStateError(
            details=ConfigurationDetails(
                media_buy_id=row.media_buy_id, package_id=row.package_id, creative_id=row.creative_id
            ),
            field=first_validation_error_field(error),
            internal_detail=error,
        ) from error


class CreativeAssignmentRepository:
    """Tenant-scoped data access for CreativeAssignment.

    All queries filter by tenant_id automatically.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------

    def get_by_creative(self, creative_id: str) -> list[CreativeAssignment]:
        """Get all assignments for a creative within the tenant."""
        return list(
            self._session.scalars(
                select(CreativeAssignment).where(
                    CreativeAssignment.tenant_id == self._tenant_id,
                    CreativeAssignment.creative_id == creative_id,
                )
            ).all()
        )

    def get_by_media_buy(self, media_buy_id: str) -> list[CreativeAssignment]:
        """Get all assignments for a media buy within the tenant."""
        return list(
            self._session.scalars(
                select(CreativeAssignment).where(
                    CreativeAssignment.tenant_id == self._tenant_id,
                    CreativeAssignment.media_buy_id == media_buy_id,
                )
            ).all()
        )

    def unapproved_creative_ids(self, media_buy_id: str) -> list[str]:
        """Creative ids assigned to *media_buy_id* that are not cleared to serve.

        The approval gate, owned here because the query is rooted at
        ``media_buy_id`` — this repository's own key — and because the tenant
        predicate then comes from ``self._tenant_id`` rather than from whatever
        the caller remembered to add. Three routes previously open-coded it and
        the three disagreed; one of them selected ``Creative`` by ``creative_id``
        alone, and that column is buyer-supplied, so another tenant's row with a
        colliding id was read for its status and blocked the approval.

        Cleared means a status in ``CLEARED_TO_SERVE``.

        An empty assignment list yields an empty result — a buy with no creatives
        is not waiting on any, which is what UC-002-ALT-MANUAL-APPROVAL-REQUIRED-08
        grades.
        """
        assignments = self.get_by_media_buy(media_buy_id)
        if not assignments:
            return []
        creatives = CreativeRepository(self._session, self._tenant_id).admin_get_by_ids(
            [a.creative_id for a in assignments]
        )
        return [c.creative_id for c in creatives if c.status not in CLEARED_TO_SERVE]

    def get_by_package(self, package_id: str) -> list[CreativeAssignment]:
        """Get all assignments for a package within the tenant."""
        return list(
            self._session.scalars(
                select(CreativeAssignment).where(
                    CreativeAssignment.tenant_id == self._tenant_id,
                    CreativeAssignment.package_id == package_id,
                )
            ).all()
        )

    def get_by_media_buy_and_package(self, media_buy_id: str, package_id: str) -> list[CreativeAssignment]:
        """Every assignment on one package OF one media buy, within the tenant.

        ``package_id`` alone is not that question: the column is not unique across
        buys, so ``get_by_package`` answers a wider one. Both of ``update_media_buy``'s
        replace-the-package's-creatives branches need this narrower key — they compute
        the added and removed creative ids from it — and each open-coded it against the
        raw session with the model imported as ``DBAssignment``.
        """
        return list(
            self._session.scalars(
                select(CreativeAssignment).where(
                    CreativeAssignment.tenant_id == self._tenant_id,
                    CreativeAssignment.media_buy_id == media_buy_id,
                    CreativeAssignment.package_id == package_id,
                )
            ).all()
        )

    def package_creative_set(self, media_buy_id: str, package_id: str) -> list[tuple[Creative, list[str] | None]]:
        """The creatives assigned to one package of one media buy, each with its ``placement_ids``.

        The package's whole creative set as the session holds it, pending writes included,
        which is what the placement-coverage rule grades once a request's assignments are in
        place. The flush is explicit: an assignment the caller added and has not flushed is
        invisible to the select on a session that does not autoflush, and the rule would
        then grade the set without it. Joined on the assignment's composite FK, so each
        creative is the assigning principal's own row.
        """
        self._session.flush()
        rows = self._session.execute(
            select(Creative, CreativeAssignment.placement_ids)
            .join(
                CreativeAssignment,
                (CreativeAssignment.creative_id == Creative.creative_id)
                & (CreativeAssignment.tenant_id == Creative.tenant_id)
                & (CreativeAssignment.principal_id == Creative.principal_id),
            )
            .where(
                CreativeAssignment.tenant_id == self._tenant_id,
                CreativeAssignment.media_buy_id == media_buy_id,
                CreativeAssignment.package_id == package_id,
            )
        ).all()
        return [(creative, placement_ids) for creative, placement_ids in rows]

    def get_existing(
        self,
        media_buy_id: str,
        package_id: str,
        creative_id: str,
        principal_id: str,
    ) -> CreativeAssignment | None:
        """Get an existing assignment by its unique composite key.

        principal_id is part of the key: the same creative_id can exist under
        two principals in one tenant (composite creatives PK), so an assignment
        match must pin the owning principal.
        """
        return self._session.scalars(
            select(CreativeAssignment).filter_by(
                tenant_id=self._tenant_id,
                media_buy_id=media_buy_id,
                package_id=package_id,
                creative_id=creative_id,
                principal_id=principal_id,
            )
        ).first()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def _scoped_package_rows(
        self, *, media_buy_id: str, package_id: str, principal_id: str
    ) -> list[CreativeAssignment]:
        """Validate the complete owning key before exposing or changing assignment rows."""
        from src.core.database.repositories.media_buy import MediaBuyRepository

        buys = MediaBuyRepository(self._session, self._tenant_id)
        buy = buys.get_by_id(media_buy_id)
        if buy is None or buy.principal_id != principal_id or buys.get_package(media_buy_id, package_id) is None:
            raise ValueError("assignment package is unavailable in this scope")
        rows = self.get_by_media_buy_and_package(media_buy_id, package_id)
        if any(row.principal_id != principal_id for row in rows):
            # Legacy sync can leave cross-principal rows (#2417). The canonical API
            # cannot expose or replace them; the old sync protocol remains unchanged.
            raise ValueError("assignment package is unavailable in this scope")
        return rows

    def get_terms_for_package(
        self,
        *,
        media_buy_id: str,
        package_id: str,
        principal_id: str,
    ) -> PackageCreativeInputs:
        """Both detached subsets, including pending writes on the caller's session."""
        self._session.flush()
        rows = self._scoped_package_rows(media_buy_id=media_buy_id, package_id=package_id, principal_id=principal_id)
        groups: dict[bool, list[LibraryCreativeAssignment]] = {False: [], True: []}
        for row in sorted(rows, key=lambda row: row.creative_id):
            groups[row.inline].append(assignment_terms_of(row))
        return PackageCreativeInputs(
            library=tuple(groups[False]),
            inline=tuple(groups[True]),
        )

    def replace_for_package(
        self,
        *,
        media_buy_id: str,
        package_id: str,
        principal_id: str,
        assignments: Sequence[LibraryCreativeAssignment],
        inline: bool,
    ) -> tuple[LibraryCreativeAssignment, ...]:
        """Replace exactly the inline or library subset, after preflighting every row.

        Rotation modes/groups/sequences need a future storage contract. Refuse them
        here rather than silently accepting terms this representation cannot retain.
        No commit: the caller's UoW owns durability and rollback.
        """
        terms = tuple(assignment_terms_of(assignment) for assignment in assignments)
        ids = {term.creative_id for term in terms}
        if len(ids) != len(terms):
            raise ValueError("duplicate creative assignment")
        rows = self._scoped_package_rows(media_buy_id=media_buy_id, package_id=package_id, principal_id=principal_id)
        if any(row.inline != inline and row.creative_id in ids for row in rows):
            raise ValueError("creative belongs to the other assignment subset")
        creatives = CreativeRepository(self._session, self._tenant_id).get_by_ids(list(ids), principal_id)
        if {creative.creative_id for creative in creatives} != ids:
            raise ValueError("creative is unavailable in this scope")

        owned = {row.creative_id: row for row in rows if row.inline == inline}
        for creative_id, row in owned.items():
            if creative_id not in ids:
                self.delete_row(row)
        for term in terms:
            if (existing := owned.get(term.creative_id)) is not None:
                existing.weight = term.weight
                existing.placement_refs = term.placement_refs
                existing.placement_ids = term.placement_ids
            else:
                self.create(
                    media_buy_id=media_buy_id,
                    package_id=package_id,
                    principal_id=principal_id,
                    creative_id=term.creative_id,
                    weight=term.weight,
                    placement_refs=term.placement_refs,
                    placement_ids=term.placement_ids,
                    inline=inline,
                )
        # Make this complete replacement visible to subsequent reads even when
        # the caller disables autoflush. The UoW still owns commit/rollback.
        self._session.flush()
        return tuple(assignment_terms_of(term) for term in sorted(terms, key=lambda term: term.creative_id))

    def create(
        self,
        *,
        media_buy_id: str,
        package_id: str,
        creative_id: str,
        principal_id: str,
        weight: float | None = 100,
        placement_ids: list[str] | None = None,
        placement_refs: list[LibraryPlacementReference] | None = None,
        inline: bool = False,
    ) -> CreativeAssignment:
        """Create a new assignment within this tenant.

        ``principal_id`` is required — the column is NOT NULL (part of the
        composite FK to creatives), so a defaulted None here would only fail
        at flush time, far from the caller.

        ``placement_ids`` is placement-specific targeting (adcp#208), carried for
        the ``creative_assignments`` branch of ``update_media_buy``; None leaves the
        column as the model defaults it, which is what every other caller wants.

        ``inline`` marks an assignment made from a package's inline ``creatives``, the set
        ``update_media_buy``'s inline replacement owns (``CreativeAssignment.inline``).

        The assignment id is minted HERE and nowhere else. ``create_media_buy`` and
        ``update_media_buy`` each generated their own ``assign_<hex>``, so the table
        carried two id shapes from four sites; nothing reads the shape.

        Does NOT commit - the caller handles that.
        """
        terms = assignment_terms_of(
            LibraryCreativeAssignment(
                creative_id=creative_id, weight=weight, placement_ids=placement_ids, placement_refs=placement_refs
            )
        )
        assignment = CreativeAssignment(
            tenant_id=self._tenant_id,
            assignment_id=str(uuid.uuid4()),
            media_buy_id=media_buy_id,
            package_id=package_id,
            creative_id=creative_id,
            principal_id=principal_id,
            weight=terms.weight,
            placement_ids=terms.placement_ids,
            placement_refs=terms.placement_refs,
            inline=inline,
            created_at=datetime.now(UTC),
        )
        self._session.add(assignment)
        return assignment

    def delete_row(self, assignment: CreativeAssignment) -> None:
        """Delete an assignment this repository already handed the caller.

        ``delete(assignment_id)`` re-selects; the replace-a-package's-creatives paths
        have just listed the rows and know which to drop, so re-reading each one by id
        is a query per row for information already in hand.
        """
        self._session.delete(assignment)

    def delete(self, assignment_id: str) -> bool:
        """Delete an assignment by its ID within this tenant.

        Returns True if deleted, False if not found.
        """
        assignment = self._session.scalars(
            select(CreativeAssignment).where(
                CreativeAssignment.tenant_id == self._tenant_id,
                CreativeAssignment.assignment_id == assignment_id,
            )
        ).first()
        if assignment is None:
            return False
        self._session.delete(assignment)
        return True

    # ------------------------------------------------------------------
    # Cross-model lookups (for assignment workflow)
    # ------------------------------------------------------------------

    def get_creative_by_id(self, creative_id: str, principal_id: str) -> Creative | None:
        """Get a creative by its full composite key (tenant + principal + creative_id).

        The creatives PK is (creative_id, tenant_id, principal_id) — a tenant-only
        lookup would match ANOTHER principal's row, letting a cross-principal
        reference pass the assignment existence gate and crash on the FK insert
        (and leak the other principal's fields into the requester's errors).
        Principal-scoped for the same reason as the sync lookup in _sync.py
        (SECURITY comment there). ``principal_id`` is required: the column is
        NOT NULL, so a None here would compile to ``IS NULL`` and silently
        match nothing instead of failing loudly.

        Delegates to CreativeRepository — the canonical composite-key lookup.
        """
        return CreativeRepository(self._session, self._tenant_id).get_by_id(creative_id, principal_id)

    def get_product_by_id(self, product_id: str) -> Product | None:
        """Get a product by tenant + product_id.

        Delegates to ProductRepository — the canonical tenant-scoped Product
        lookup.
        """
        from src.core.database.repositories.product import ProductRepository

        return ProductRepository(self._session, self._tenant_id).get_by_id(product_id)

    def commit(self) -> None:
        """Commit the current transaction."""
        self._session.commit()
