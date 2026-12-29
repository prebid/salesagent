"""MediaBuy repository — tenant-scoped data access for media buys and packages.

Core invariant: every query includes tenant_id in the WHERE clause. The tenant_id
is set at construction time and injected into all queries automatically.

Cross-tenant queries (for schedulers) use class methods that explicitly accept a
session and do not enforce tenant isolation — these are system-level operations.

        (write methods)
"""

from __future__ import annotations

import datetime
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, select
from sqlalchemy.orm import Session, joinedload

from src.core.database.models import (
    CreativeAssignment,
    DeliverySimulationConfig,
    MediaBuy,
    MediaPackage,
    PersistedMediaBuyStatus,
)
from src.core.database.repositories.effects import SessionEffectsMixin
from src.core.errors.details import EntityRefDetails
from src.core.idempotency_canonical import canonical_request_hash
from src.core.stored_package import StoredPackage

if TYPE_CHECKING:
    from adcp.types.domains.core.format_id import FormatReferenceStructuredObject as LibraryFormatId
    from adcp.types.domains.core.package_format_snapshot import PackageFormatSnapshot as LibraryPackageFormatSnapshot

    from src.core.schemas import PackageRequest


@dataclass(frozen=True)
class RequestedPackage:
    """One package of a create request, and what the seller decided for it before the row is written.

    ``request`` is the buyer's package as sent; the row records it (product, budget, targeting,
    creatives, formats). ``package_id`` is the id the seller minted for it, ``pricing_info`` the
    pricing option the seller resolved, and ``paused`` the state the adapter reported, or the
    buyer's ask on a buy parked for approval.

    ``formats_to_provide`` and ``format_ids_to_provide`` come from the declaration the package's
    selector selected, which the caller resolved and this repository cannot. ``core/package.json``
    requires a package to "retain and return this checklist" and says "the live Product is never
    substituted for the package snapshot", so a later read answers from the row. ``minItems: 1``
    on ``formats_to_provide`` means an empty selection records None.

    ``booked_format_contract`` is the product's contract at create, kept for a package that
    selected nothing (``format_resolver.booked_format_contract`` reads it). It stays on the
    row and never reaches the wire.
    """

    package_id: str
    request: PackageRequest
    pricing_info: dict[str, Any] | None
    paused: bool = False
    formats_to_provide: list[LibraryPackageFormatSnapshot] | None = None
    format_ids_to_provide: list[LibraryFormatId] | None = None
    booked_format_contract: dict[str, list[Any]] | None = None


def stored_line_item_id(package: MediaPackage) -> str | None:
    """The ad server line item a package row stores, None for a package not booked as one."""
    return (package.package_config or {}).get("platform_line_item_id")


def stored_package_of(package: MediaPackage) -> StoredPackage:
    """The adapter's view of the package *package*: the one reader of the row for ``StoredPackage``.

    Pricing comes from ``pricing_info``, the terms ``_requested_package_row`` stores
    (``pricing_helpers`` writes ``pricing_model`` and ``currency``). A package stored without
    them is read as CPM in USD, the defaults the GAM budget sync has always applied.
    """
    config = package.package_config or {}
    pricing = config.get("pricing_info") or {}
    return StoredPackage(
        package_id=package.package_id,
        platform_line_item_id=stored_line_item_id(package),
        pricing_model=str(pricing.get("pricing_model") or "cpm").lower(),
        currency=pricing.get("currency") or "USD",
        paused=bool(config.get("paused", False)),
        product_id=config.get("product_id"),
        budget=float(package.budget) if package.budget is not None else None,
        broadstreet_advertisement_ids=tuple(config.get("broadstreet_advertisement_ids") or ()),
    )


class MediaBuyRepository(SessionEffectsMixin):
    """Tenant-scoped data access for MediaBuy and MediaPackage.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation — there is no way to query across tenants.

    Write methods add objects to the session but never commit — the Unit of Work
    (MediaBuyUoW) handles commit/rollback at the boundary.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    # "revision" and "confirmed_at" are repository-managed — "revision" is bumped on
    # every successful mutation (see _bump_revision) and "confirmed_at" is stamped
    # write-once the first time the buy reaches a committed status (see
    # _stamp_confirmation_if_needed). Callers may never write either directly:
    # letting update_fields set confirmed_at would walk straight through the
    # write-once guard, because the stamp helper no-ops on an already-set value.
    _MEDIA_BUY_IMMUTABLE_FIELDS: frozenset[str] = frozenset(
        {"tenant_id", "media_buy_id", "created_at", "revision", "confirmed_at"}
    )
    _PACKAGE_IMMUTABLE_FIELDS: frozenset[str] = frozenset({"media_buy_id", "package_id"})

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Single MediaBuy lookups
    # ------------------------------------------------------------------

    def get_by_id(self, media_buy_id: str) -> MediaBuy | None:
        """Get a media buy by its ID within the tenant."""
        return self._session.scalars(
            select(MediaBuy).where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.media_buy_id == media_buy_id,
            )
        ).first()

    def get_by_id_or_raise(self, media_buy_id: str) -> MediaBuy:
        """Get a media buy by ID or raise ``AdCPMediaBuyNotFoundError``.

        Collapses the "look up the media buy, raise the typed not-found if it
        does not exist" guard duplicated across the update tool into one place.
        Coexists with ``get_by_id`` — callers that deliberately tolerate ``None``
        keep using that.
        """
        media_buy = self.get_by_id(media_buy_id)
        if media_buy is None:
            from src.core.exceptions import AdCPMediaBuyNotFoundError

            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))
        return media_buy

    def lock_revision(self, media_buy_id: str) -> int | None:
        """Lock the media buy's row for this transaction and return its current revision.

        ``SELECT ... FOR NO KEY UPDATE``: the row stays locked until the Unit of Work ends,
        so no other writer can bump the revision between a caller's comparison against this
        value and the bump its own write makes. That is the atomicity the update request's
        ``revision`` demands of the check. ``NO KEY`` is the lock PostgreSQL's own UPDATE of
        a non-key column takes: it serializes writers of this row but not inserts of rows
        that reference it (packages, webhook delivery logs), which take ``FOR KEY SHARE``.
        ``None`` when the buy is not in this tenant.
        """
        return self._session.scalars(
            select(MediaBuy.revision)
            .where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.media_buy_id == media_buy_id,
            )
            .with_for_update(key_share=True)
        ).first()

    def find_by_idempotency_key(
        self, idempotency_key: str, principal_id: str, account_id: str | None = None
    ) -> MediaBuy | None:
        """Find an existing media buy by idempotency_key within (tenant, principal, account).

        The AdCP idempotency scope is (agent, account, key): the same key under a
        different account is an independent request, never a hit. ``account_id is
        None`` matches rows stored with no account (``IS NULL``), mirroring the
        NULLS NOT DISTINCT unique backstop index.
        """
        return self._session.scalars(
            select(MediaBuy).where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.principal_id == principal_id,
                # SQLAlchemy renders ``== None`` as ``IS NULL`` — matches no-account rows.
                MediaBuy.account_id == account_id,
                MediaBuy.idempotency_key == idempotency_key,
            )
        ).first()

    def get_by_id_or_idempotency_key(
        self, identifier: str, principal_id: str, account_id: str | None = None
    ) -> MediaBuy | None:
        """Get a media buy by ID first, then fall back to idempotency_key.

        ``account_id`` scopes the idempotency-key fallback to the spec's
        (agent, account, key) tuple. It is threaded through to
        ``find_by_idempotency_key`` rather than dropped — otherwise the
        fallback would silently match only no-account (``IS NULL``) rows.
        """
        result = self.get_by_id(identifier)
        if result is None:
            result = self.find_by_idempotency_key(identifier, principal_id, account_id=account_id)
        return result

    # ------------------------------------------------------------------
    # List queries
    # ------------------------------------------------------------------

    def get_by_principal(
        self,
        principal_id: str,
        *,
        media_buy_ids: list[str] | None = None,
        statuses: list[PersistedMediaBuyStatus] | None = None,
        account_id: str | None = None,
    ) -> list[MediaBuy]:
        """Get media buys for a principal within the tenant.

        Filters are combined with AND. Pass None to skip a filter.
        """
        stmt = select(MediaBuy).where(
            MediaBuy.tenant_id == self._tenant_id,
            MediaBuy.principal_id == principal_id,
        )
        if media_buy_ids is not None:
            stmt = stmt.where(MediaBuy.media_buy_id.in_(media_buy_ids))
        if statuses is not None:
            stmt = stmt.where(MediaBuy.status.in_(statuses))
        if account_id is not None:
            stmt = stmt.where(MediaBuy.account_id == account_id)
        return list(self._session.scalars(stmt).all())

    def get_active(self) -> list[MediaBuy]:
        """Get all active media buys for the tenant."""
        return list(
            self._session.scalars(
                select(MediaBuy).where(
                    MediaBuy.tenant_id == self._tenant_id,
                    MediaBuy.status.in_(["active", "approved"]),
                )
            ).all()
        )

    # ------------------------------------------------------------------
    # Package queries — tenant isolation through MediaBuy FK join
    # ------------------------------------------------------------------

    def get_packages(self, media_buy_id: str) -> list[MediaPackage]:
        """Get all packages for a media buy, verified to belong to this tenant.

        Joins through MediaBuy to enforce tenant isolation — MediaPackage has
        no tenant_id column, so we verify via the parent MediaBuy.
        """
        return list(
            self._session.scalars(
                select(MediaPackage)
                .join(MediaBuy, MediaPackage.media_buy_id == MediaBuy.media_buy_id)
                .where(
                    MediaBuy.tenant_id == self._tenant_id,
                    MediaPackage.media_buy_id == media_buy_id,
                )
            ).all()
        )

    def get_stored_packages(self, media_buy_id: str) -> list[StoredPackage]:
        """Every package of the buy as an adapter reads it (``stored_package_of``)."""
        return [stored_package_of(package) for package in self.get_packages(media_buy_id)]

    def buy_packages_of_creative(self, creative_id: str, principal_id: str) -> list[tuple[MediaBuy, MediaPackage]]:
        """Each package of the principal's own buys that the principal's creative is assigned to, with its buy."""
        rows = self._session.execute(
            select(MediaBuy, MediaPackage)
            .join(MediaPackage, MediaPackage.media_buy_id == MediaBuy.media_buy_id)
            .join(
                CreativeAssignment,
                and_(
                    CreativeAssignment.tenant_id == MediaBuy.tenant_id,
                    CreativeAssignment.principal_id == MediaBuy.principal_id,
                    CreativeAssignment.media_buy_id == MediaBuy.media_buy_id,
                    CreativeAssignment.package_id == MediaPackage.package_id,
                ),
            )
            .where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.principal_id == principal_id,
                CreativeAssignment.creative_id == creative_id,
            )
        ).all()
        return [(buy, package) for buy, package in rows]

    def get_package(self, media_buy_id: str, package_id: str) -> MediaPackage | None:
        """Get a specific package, verified to belong to this tenant."""
        return self._session.scalars(
            select(MediaPackage)
            .join(MediaBuy, MediaPackage.media_buy_id == MediaBuy.media_buy_id)
            .where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaPackage.media_buy_id == media_buy_id,
                MediaPackage.package_id == package_id,
            )
        ).first()

    def get_package_or_raise(self, media_buy_id: str, package_id: str, *, field: str | None = None) -> MediaPackage:
        """Get a package or raise ``AdCPPackageNotFoundError``, naming *field* when given.

        Collapses the package fetch-and-raise guard duplicated across the update
        tool. Coexists with ``get_package`` for callers that tolerate ``None``.
        """
        package = self.get_package(media_buy_id, package_id)
        if package is None:
            from src.core.exceptions import AdCPPackageNotFoundError

            raise AdCPPackageNotFoundError(
                details=EntityRefDetails(package_id=package_id, media_buy_id=media_buy_id),
                field=field,
            )
        return package

    def get_packages_for_ids(self, media_buy_ids: list[str]) -> dict[str, list[MediaPackage]]:
        """Get packages for multiple media buys, grouped by media_buy_id.

        Only returns packages for media buys belonging to this tenant.
        Media buy IDs not belonging to this tenant are silently excluded.
        """
        if not media_buy_ids:
            return {}

        packages = self._session.scalars(
            select(MediaPackage)
            .join(MediaBuy, MediaPackage.media_buy_id == MediaBuy.media_buy_id)
            .where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaPackage.media_buy_id.in_(media_buy_ids),
            )
        ).all()

        result: dict[str, list[MediaPackage]] = {}
        for pkg in packages:
            result.setdefault(pkg.media_buy_id, []).append(pkg)
        return result

    def find_package_with_media_buy(self, package_id: str, principal_id: str) -> tuple[MediaPackage, MediaBuy] | None:
        """Find a package and its parent media buy by package_id, on the caller's buys.

        Useful when you only have a package_id and need to resolve the parent
        media buy (e.g. during creative-to-package assignment).

        Scoped to the principal as well as the tenant: a package hangs off a media
        buy one principal owns, so a tenant-only lookup resolves another principal's
        package and the caller writes an assignment onto a buy that is not theirs.
        AdCP 3.1.1 ``enums/error-code.json`` MEDIA_BUY_NOT_FOUND reads "does not
        exist or is not accessible to the requesting agent", so a buy the caller
        cannot reach is not found, and neither are its packages. ``principal_id`` is
        required for the reason ``CreativeRepository.get_creative_by_id`` gives: the
        column is NOT NULL, so a None here would compile to ``IS NULL`` and silently
        match nothing instead of failing loudly.

        Returns (MediaPackage, MediaBuy) tuple or None if not found.
        """
        result = self._session.execute(
            select(MediaPackage, MediaBuy)
            .join(MediaBuy, MediaPackage.media_buy_id == MediaBuy.media_buy_id)
            .where(
                MediaPackage.package_id == package_id,
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.principal_id == principal_id,
            )
        ).first()
        if result is None:
            return None
        return result[0], result[1]

    # ------------------------------------------------------------------
    # Tenant-wide list queries (for admin/dashboard)
    # ------------------------------------------------------------------

    def list_all(self) -> list[MediaBuy]:
        """Get all media buys for the tenant."""
        return list(self._session.scalars(select(MediaBuy).where(MediaBuy.tenant_id == self._tenant_id)).all())

    def list_by_statuses(self, statuses: list[PersistedMediaBuyStatus]) -> list[MediaBuy]:
        """Get media buys for the tenant filtered by status list."""
        return list(
            self._session.scalars(
                select(MediaBuy).where(
                    MediaBuy.tenant_id == self._tenant_id,
                    MediaBuy.status.in_(statuses),
                )
            ).all()
        )

    def list_recent(
        self,
        limit: int = 10,
        *,
        eager_load_principal: bool = False,
    ) -> list[MediaBuy]:
        """Get the most recent media buys for the tenant, ordered by created_at desc."""
        stmt = (
            select(MediaBuy)
            .where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.media_buy_id.isnot(None),
            )
            .order_by(MediaBuy.created_at.desc())
            .limit(limit)
        )
        if eager_load_principal:
            stmt = stmt.options(joinedload(MediaBuy.principal))
        return list(self._session.scalars(stmt).all())

    def list_in_flight_on_date(
        self,
        target_date: datetime.date,
        statuses: list[PersistedMediaBuyStatus] | None = None,
    ) -> list[MediaBuy]:
        """Get media buys whose flight period covers target_date.

        Useful for revenue trend calculations.
        """
        stmt = select(MediaBuy).where(
            MediaBuy.tenant_id == self._tenant_id,
            MediaBuy.start_date <= target_date,
            MediaBuy.end_date >= target_date,
        )
        if statuses:
            stmt = stmt.where(MediaBuy.status.in_(statuses))
        return list(self._session.scalars(stmt).all())

    def list_all_ordered_by_created(self) -> list[MediaBuy]:
        """Get all media buys for the tenant, ordered by created_at desc."""
        return list(
            self._session.scalars(
                select(MediaBuy).where(MediaBuy.tenant_id == self._tenant_id).order_by(MediaBuy.created_at.desc())
            ).all()
        )

    # ------------------------------------------------------------------
    # MediaBuy writes
    # ------------------------------------------------------------------

    def create_from_request(
        self,
        *,
        seller_committed: bool = False,
        media_buy_id: str,
        req: Any,
        principal_id: str,
        advertiser_name: str,
        budget: Decimal | float,
        currency: str,
        start_time: datetime.datetime,
        end_time: datetime.datetime,
        status: PersistedMediaBuyStatus = PersistedMediaBuyStatus.DRAFT,
        order_name: str | None = None,
        campaign_objective: str | None = None,
        kpi_goal: str | None = None,
        packages: Sequence[RequestedPackage] = (),
        by_alias: bool = False,
        created_at: datetime.datetime | None = None,
        account_id: str | None = None,
        creative_deadline: datetime.datetime | None = None,
    ) -> MediaBuy:
        """Create a MediaBuy from a request model, serializing raw_request at the DB boundary.

        This is the preferred method for creating media buys from _impl functions.
        The request model is serialized here (not in business logic) per the
        no-model-dump-in-impl architectural principle.

        Args:
            media_buy_id: Unique media buy identifier.
            req: CreateMediaBuyRequest Pydantic model (serialized here, not by caller).
            principal_id: Principal ID for ownership.
            advertiser_name: Display name of the advertiser.
            budget: Total budget for the media buy.
            currency: Currency code (e.g., "USD").
            start_time: Campaign start time.
            end_time: Campaign end time.
            status: Initial status (default: "draft").
            order_name: Order name (defaults to req.po_number or "Order-{id}").
            campaign_objective: Optional campaign objective.
            kpi_goal: Optional KPI goal.
            packages: The request's packages, in request order, each with its minted id. One
                package row is written per entry, in the same flush as the buy, and each id is
                injected into the stored request's package at the same position. The rows are
                part of the create, so they do not bump the buy's revision.
            by_alias: Whether to serialize with field aliases (e.g., content_uri).
            created_at: Optional explicit created_at timestamp.
            account_id: Resolved account scope (AdCP idempotency scope is agent+account+key).
            creative_deadline: The buy-level creative deadline the adapter reported, or None.

        Returns:
            The created MediaBuy ORM object (added to session, not committed).
        """
        raw = req.model_dump(mode="json", by_alias=by_alias)
        raw_packages = raw.get("packages") or []
        for raw_package, requested in zip(raw_packages, packages, strict=False):
            raw_package["package_id"] = requested.package_id

        kwargs: dict[str, Any] = {
            "media_buy_id": media_buy_id,
            "tenant_id": self._tenant_id,
            "principal_id": principal_id,
            "idempotency_key": getattr(req, "idempotency_key", None),
            "order_name": order_name or getattr(req, "po_number", None) or f"Order-{media_buy_id}",
            "name": getattr(req, "name", None),
            "advertiser_name": advertiser_name,
            "budget": budget,
            "currency": currency,
            "start_date": start_time.date(),
            "end_date": end_time.date(),
            "start_time": start_time,
            "end_time": end_time,
            "status": PersistedMediaBuyStatus.parse(status, media_buy_id=media_buy_id),
            "raw_request": raw,
            # The DURABLE conflict signal, computed HERE from the request this method already
            # holds. It outlives the idempotency cache row: once that row is evicted, this
            # column is all the seller has to tell a faithful retry from a key reused for a
            # different request. ``raw_request`` above cannot serve -- it carries injected
            # package_ids and alias-dependent names, so it is not canonicalizable.
            #
            # Computed rather than passed in. It used to be a parameter, threaded from a
            # transport through the _impl, which is how the whole per-transport hash
            # arrangement started; a repository is not an ``_impl``, so it may canonicalize
            # the request it was handed.
            "payload_hash": canonical_request_hash(req) if getattr(req, "idempotency_key", None) else None,
            "creative_deadline": creative_deadline,
        }
        if campaign_objective is not None:
            kwargs["campaign_objective"] = campaign_objective
        if kpi_goal is not None:
            kwargs["kpi_goal"] = kpi_goal
        if created_at is not None:
            kwargs["created_at"] = created_at
        if account_id is not None:
            kwargs["account_id"] = account_id

        media_buy = MediaBuy(**kwargs)
        self._stamp_confirmation_if_needed(media_buy, seller_committed=seller_committed)
        self._session.add(media_buy)
        for requested in packages:
            self._session.add(self._requested_package_row(media_buy_id, requested, currency))
        self._session.flush()
        return media_buy

    @staticmethod
    def _requested_package_row(media_buy_id: str, requested: RequestedPackage, currency: str) -> MediaPackage:
        """The package row for one requested package: what the buyer booked, as the request carried it.

        The budget is stored as ``{"total", "currency"}``, its currency the pricing option's when
        the seller resolved one and the buy's otherwise; the ``budget`` and ``bid_price`` columns
        carry the same values.

        ``pricing_option_id`` and ``catalogs`` are here because update_media_buy's
        ``affected_packages`` report them off the row (``core/package.json``;
        ``media-buy/package-update.json``: "Omit to leave catalogs unchanged"). Models go in, not
        dicts: the JSONType column serializes them through the engine's serializer.
        """
        request = requested.request
        return MediaBuyRepository.package_row(
            media_buy_id,
            requested.package_id,
            currency,
            product_id=request.product_id,
            pricing_option_id=request.pricing_option_id,
            budget=request.budget,
            paused=requested.paused,
            pricing_info=requested.pricing_info,
            creative_ids=request.creative_ids,
            format_ids=request.format_ids,
            catalogs=request.catalogs,
            impressions=request.impressions,
            targeting_overlay=request.targeting_overlay,
            package_context=request.context,
            start_time=request.start_time,
            end_time=request.end_time,
            formats_to_provide=requested.formats_to_provide,
            format_ids_to_provide=requested.format_ids_to_provide,
            booked_format_contract=requested.booked_format_contract,
        )

    @staticmethod
    def package_row(
        media_buy_id: str,
        package_id: str,
        currency: str,
        *,
        product_id: str | None,
        pricing_option_id: str | None,
        budget: Any,
        paused: bool,
        pricing_info: dict[str, Any] | None,
        creative_ids: Any,
        format_ids: Any,
        catalogs: Any,
        impressions: Any,
        targeting_overlay: Any,
        package_context: Any,
        start_time: Any,
        end_time: Any,
        booked_format_contract: dict[str, Any] | None,
        formats_to_provide: Any = None,
        format_ids_to_provide: Any = None,
    ) -> MediaPackage:
        """Store resolved booking terms once, whether the package was requested or seeded."""
        from src.core.format_resolver import BOOKED_FORMAT_CONTRACT

        terms = pricing_info or {}
        price = terms.get("bid_price")
        return MediaPackage(
            media_buy_id=media_buy_id,
            package_id=package_id,
            budget=Decimal(str(budget)) if budget is not None else None,
            bid_price=Decimal(str(price)) if price is not None else None,
            package_config={
                "package_id": package_id,
                "paused": paused,
                "product_id": product_id,
                "pricing_option_id": pricing_option_id,
                "budget": {"total": float(budget), "currency": terms.get("currency", currency)}
                if budget is not None
                else None,
                "targeting_overlay": targeting_overlay,
                "creative_ids": creative_ids,
                "format_ids": format_ids,
                "catalogs": catalogs,
                "formats_to_provide": formats_to_provide,
                "format_ids_to_provide": format_ids_to_provide,
                BOOKED_FORMAT_CONTRACT: booked_format_contract,
                "pricing_info": pricing_info,
                "impressions": impressions,
                "context": package_context,
                "start_time": start_time,
                "end_time": end_time,
            },
        )

    def create(self, media_buy: MediaBuy, *, seller_committed: bool = False) -> MediaBuy:
        """Persist a new media buy within this tenant.

        The media_buy.tenant_id must match the repository's tenant_id.
        Raises ValueError if there is a tenant mismatch.

        Does NOT commit — the UoW handles that.

        Stamps ``confirmed_at`` before the flush, so a caller-built row that is
        already in a committed status cannot be persisted with a NULL
        seller-commitment instant. This is a forward-lock rather than a fix for a
        live path: today every production create goes through
        ``create_from_request`` (this method has no production callers), but both
        entry points must hold the invariant or the next caller to pick this one
        reopens the hole.
        """
        if media_buy.tenant_id != self._tenant_id:
            raise ValueError(
                f"Tenant mismatch: media_buy.tenant_id={media_buy.tenant_id!r} "
                f"!= repository tenant_id={self._tenant_id!r}"
            )
        # The caller built this row itself, so its status column is still a raw
        # string; parse it at the door like any other untyped input.
        media_buy.status = PersistedMediaBuyStatus.parse(media_buy.status, media_buy_id=media_buy.media_buy_id)
        self._stamp_confirmation_if_needed(media_buy, seller_committed=seller_committed)
        self._session.add(media_buy)
        self._session.flush()
        return media_buy

    def restore_state(
        self, media_buy: MediaBuy, *, revision: int | None, confirmed_at: datetime.datetime | None
    ) -> MediaBuy:
        """Set the *revision* and *confirmed_at* a buy already reached, where given. Does NOT commit.

        For a buy recorded at a known state rather than created by a buyer: the sandbox
        compliance controller's ``seed_media_buy`` fixture states both
        (comply-test-controller.mdx, seed_media_buy). Creation through :meth:`create` stamps
        the defaults; this overwrites them with the stated ones, here because this repository
        is the one writer of both fields.
        """
        if revision is not None:
            media_buy.revision = revision
        if confirmed_at is not None:
            media_buy.confirmed_at = confirmed_at
        self._session.flush()
        return media_buy

    @staticmethod
    def _bump_revision(media_buy: MediaBuy) -> None:
        """Increment the persisted monotonic revision counter by 1.

        Assigning a SQL expression rather than doing a Python read-modify-write is
        deliberate: it emits ``UPDATE ... SET revision = revision + 1``, so the
        database serializes concurrent bumps. A read-modify-write would let
        two mutations that read the same value write the same value, and ``revision``
        is the buyer's optimistic-concurrency token — it MUST strictly increase on
        every successful mutation, including two landing in the same clock tick.

        The attribute holds a SQL expression until the next refresh, so a caller
        reading ``media_buy.revision`` between this call and the flush gets that
        expression object rather than an int.

        That does NOT announce itself. Measured across ten read shapes, only two raise
        — ``int(x)`` and ``bool(x)``. Arithmetic and comparison, the two an earlier
        version of this docstring named as the raising cases, silently build a further
        SQL expression: ``x + 1`` and ``x > 2`` both succeed and return an object, not a
        number.

        The ground that actually holds the invariant is the call sites, not the type.
        Four of the five direct callers flush on the very next line, and the fifth is
        ``_bump_parent_revision``, whose own two callers both flush on their next line.
        So no exercised path reads the attribute while it holds an expression. There is
        no guard here because the window is closed by construction rather than detected
        — but if a future caller stops flushing, nothing will raise.
        """
        media_buy.revision = MediaBuy.revision + 1

    @staticmethod
    def _stamp_confirmation_if_needed(media_buy: MediaBuy, *, seller_committed: bool) -> bool:
        """Write ``confirmed_at`` the first time the seller actually commits.

        Write-once by design: ``confirmed_at`` is the instant the seller committed to
        running the buy, so it must stay stable across every later transition rather
        than tracking the most recent one. Returns whether it stamped.

        ``seller_committed`` is passed by the caller and is NOT inferred from status.
        It used to be ``is_media_buy_seller_confirmed(media_buy.status)``, and that
        proxy is lossy at exactly one member: ``media_buy_create._compute_status``
        returns PENDING_CREATIVES for ``not has_creatives or not creatives_approved``,
        which is two different states wearing one name --

          * ``not has_creatives``     an auto-approved buy with nothing supplied yet.
                                      The adapter WAS contacted; the seller committed.
          * ``not creatives_approved`` a buy held on creative review. The hold returns
                                      before the adapter is ever reached; no commitment.

        A status-keyed rule must be wrong about one of them, whichever way it is set:
        including the member minted a commitment for a held buy that a later failure
        carried to its grave, and excluding it dropped the commitment an auto-approved
        buy had genuinely earned.

        Commitment is an EVENT, so it is recorded where it happens. The two writers
        that know are the synchronous create after the adapter returns, and the single
        post-adapter approval writer. Every other caller leaves the default and cannot
        mint one by accident -- fail-closed, because a false commitment instant is
        buyer-visible and write-once, while a missing one is corrected by the next
        genuine commit.

        Pinned contract: ``create-media-buy-response.json`` @ 3.2.7 branch0 types
        ``confirmed_at`` ["string","null"], lists it in ``required``, and describes it
        as "ISO 8601 timestamp when this media buy was committed by the seller... May
        be null in deferred or manual-approval flows until seller commitment occurs" --
        an event, in the spec's own words. Its constraint on the status is that a null
        value forbids ``media_buy_status == "active"``, which holds: ACTIVE is only ever
        reached through a writer that commits.

        Graded by @T-UC-002-v31-success-revision-and-actions (the auto-approval branch,
        which requires a timestamp) and by the approval-route integration tests (the
        held branch, which requires NULL). Settles the question filed as #2116.
        """
        if media_buy.confirmed_at is not None:
            return False
        if not seller_committed:
            return False
        media_buy.confirmed_at = datetime.datetime.now(datetime.UTC)
        return True

    def update_status(
        self,
        media_buy_id: str,
        status: PersistedMediaBuyStatus,
        *,
        seller_committed: bool = False,
        approved_at: datetime.datetime | None = None,
        approved_by: str | None = None,
        creative_deadline: datetime.datetime | None = None,
    ) -> MediaBuy | None:
        """Update the status of a media buy within this tenant.

        Returns the updated MediaBuy, or None if not found in this tenant.

        ``creative_deadline`` is the buy-level deadline the adapter reported when it
        created the order. The approval path records it in this same write, so a
        manually approved buy keeps it the way ``create_from_request`` keeps it for an
        auto-approved one. None leaves the column as it is.

        The status must be a member of the persisted vocabulary. Rejecting an
        unknown value HERE is what lets every reader stop guessing: the wire
        projection maps persisted statuses to protocol ones, and a value it has no
        row for would otherwise be reported as a generic serving state — publishing
        ``active`` for a state nobody defined, with no commitment instant to go with
        it, which the pinned response schema forbids. A closed vocabulary is enforced
        where values enter, not interpreted where they are read.
        """
        normalized = PersistedMediaBuyStatus.parse(status, media_buy_id=media_buy_id)
        media_buy = self.get_by_id(media_buy_id)
        if media_buy is None:
            return None
        # Store the canonical spelling: casing is not meaning, so it is normalized
        # once here rather than tolerated by every downstream reader.
        media_buy.status = normalized
        if approved_at is not None:
            media_buy.approved_at = approved_at
        if approved_by is not None:
            media_buy.approved_by = approved_by
        if creative_deadline is not None:
            media_buy.creative_deadline = creative_deadline
        # Stamp before bumping: _bump_revision leaves revision holding a SQL
        # expression, and reading any attribute after that can trigger a refresh
        # mid-mutation. The stamp reads status and confirmed_at, so it goes first.
        self._stamp_confirmation_if_needed(media_buy, seller_committed=seller_committed)
        self._bump_revision(media_buy)
        self._session.flush()
        return media_buy

    def update_fields(self, media_buy_id: str, *, seller_committed: bool = False, **kwargs: Any) -> MediaBuy | None:
        """Update arbitrary fields on a media buy within this tenant.

        Only updates fields that are valid MediaBuy column attributes.
        Returns the updated MediaBuy, or None if not found in this tenant.
        Raises ValueError if any kwarg is not a valid MediaBuy attribute or
        if the caller attempts to update an immutable field (tenant_id,
        media_buy_id, created_at, revision, confirmed_at).
        """
        blocked = self._MEDIA_BUY_IMMUTABLE_FIELDS & kwargs.keys()
        if blocked:
            raise ValueError(f"Cannot update immutable field(s): {', '.join(sorted(blocked))}")
        # status is mutable here, so this door needs the same vocabulary check
        # update_status applies — otherwise the closed vocabulary is enforced on one
        # write path and bypassable on another.
        if "status" in kwargs:
            kwargs["status"] = PersistedMediaBuyStatus.parse(kwargs["status"], media_buy_id=media_buy_id)
        media_buy = self.get_by_id(media_buy_id)
        if media_buy is None:
            return None
        for key, value in kwargs.items():
            if not hasattr(media_buy, key):
                raise ValueError(f"MediaBuy has no attribute {key!r}")
            setattr(media_buy, key, value)
        # Same ordering rule as update_status: stamp (which reads attributes) before
        # the bump (which replaces one with a SQL expression).
        self._stamp_confirmation_if_needed(media_buy, seller_committed=seller_committed)
        self._bump_revision(media_buy)
        self._session.flush()
        return media_buy

    # ------------------------------------------------------------------
    # MediaPackage writes
    # ------------------------------------------------------------------

    def _bump_parent_revision(self, media_buy_id: str) -> None:
        """Fetch the parent buy and move its concurrency token.

        Package-level writes change what the buyer sees on the media buy, so they
        move its revision too: they persist the package directly on the session
        rather than going through update_status / update_fields, which would
        otherwise leave the parent's token stale.

        For the two package writers that hold only the package (set_package_config_keys,
        update_package_fields). The two that already hold the parent row
        (create_package, create_packages_bulk) call ``_bump_revision`` directly rather
        than paying for a second lookup.

        Raises rather than skipping when the parent is missing: get_package joins
        through MediaBuy under the tenant filter, so a package that was found
        guarantees a parent that exists. Swallowing a miss here would leave the
        buyer's concurrency token stale with no signal.
        """
        self._bump_revision(self.get_by_id_or_raise(media_buy_id))

    def create_package(
        self,
        media_buy_id: str,
        package_id: str,
        package_config: dict,
        *,
        budget: Decimal | None = None,
        bid_price: Decimal | None = None,
        pacing: str | None = None,
    ) -> MediaPackage:
        """Create a new package for a media buy within this tenant.

        Verifies the parent media buy belongs to this tenant before creating.
        Raises ValueError if the media buy is not found in this tenant.
        """
        media_buy = self.get_by_id(media_buy_id)
        if media_buy is None:
            raise ValueError(f"MediaBuy {media_buy_id!r} not found in tenant {self._tenant_id!r}")
        package = MediaPackage(
            media_buy_id=media_buy_id,
            package_id=package_id,
            package_config=package_config,
            budget=budget,
            bid_price=bid_price,
            pacing=pacing,
        )
        self._session.add(package)
        self._bump_revision(media_buy)
        self._session.flush()
        return package

    def set_package_config_keys(self, media_buy_id: str, package_id: str, /, **keys: Any) -> MediaPackage:
        """Set *keys* in the package's ``package_config``, keep the rest, and move the buy's revision.

        The two ids are positional-only, so a stored key may share their names: a package
        stores its own ``package_id`` in ``package_config``.

        Raises ``AdCPPackageNotFoundError`` when the buy holds no such package. A new
        document is assigned, so the JSON column records the change without ``flag_modified``.
        """
        package = self.get_package_or_raise(media_buy_id, package_id)
        package.package_config = {**(package.package_config or {}), **keys}
        self._bump_parent_revision(media_buy_id)
        self._session.flush()
        return package

    def update_package_fields(
        self,
        media_buy_id: str,
        package_id: str,
        **kwargs: Any,
    ) -> MediaPackage | None:
        """Update arbitrary fields on a package within this tenant.

        Only updates fields that are valid MediaPackage column attributes.
        Returns the updated MediaPackage, or None if not found.
        Raises ValueError if any kwarg is not a valid MediaPackage attribute or
        if the caller attempts to update an immutable field (media_buy_id,
        package_id).
        """
        blocked = self._PACKAGE_IMMUTABLE_FIELDS & kwargs.keys()
        if blocked:
            raise ValueError(f"Cannot update immutable field(s): {', '.join(sorted(blocked))}")
        package = self.get_package(media_buy_id, package_id)
        if package is None:
            return None
        for key, value in kwargs.items():
            if not hasattr(package, key):
                raise ValueError(f"MediaPackage has no attribute {key!r}")
            setattr(package, key, value)
        self._bump_parent_revision(media_buy_id)
        self._session.flush()
        return package

    # ------------------------------------------------------------------
    # Bulk operations
    # ------------------------------------------------------------------

    def create_packages_bulk(
        self,
        media_buy_id: str,
        packages: list[MediaPackage],
    ) -> list[MediaPackage]:
        """Create multiple packages for a media buy within this tenant.

        Verifies the parent media buy belongs to this tenant before creating.
        Each package's media_buy_id must match the provided media_buy_id.
        Raises ValueError if the media buy is not found or if any package
        has a mismatched media_buy_id.
        """
        media_buy = self.get_by_id(media_buy_id)
        if media_buy is None:
            raise ValueError(f"MediaBuy {media_buy_id!r} not found in tenant {self._tenant_id!r}")
        for pkg in packages:
            if pkg.media_buy_id != media_buy_id:
                raise ValueError(
                    f"Package {pkg.package_id!r} has media_buy_id={pkg.media_buy_id!r} but expected {media_buy_id!r}"
                )
            self._session.add(pkg)
        self._bump_revision(media_buy)
        self._session.flush()
        return packages

    def delete_by_ids(self, media_buy_ids: Collection[str]) -> None:
        """Delete *media_buy_ids* in this tenant, with their packages, assignments and simulated delivery.

        Does NOT commit. The assignments, packages and the delivery report the mock ad server
        serves (``delivery_simulation_configs``) are deleted first, by statement: none of them
        cascades from ``media_buys`` in the database, and a report left behind would be served
        for a later buy under the same id. Nothing else is touched: the creatives stay in
        the library, and the idempotency ledger (``idempotency_attempts``), which is keyed by
        request rather than by row, keeps every entry.
        """
        ids = list(media_buy_ids)
        if not ids:
            return
        owned = select(MediaBuy.media_buy_id).where(
            MediaBuy.tenant_id == self._tenant_id, MediaBuy.media_buy_id.in_(ids)
        )
        self._session.execute(delete(CreativeAssignment).where(CreativeAssignment.media_buy_id.in_(owned)))
        self._session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id.in_(owned)))
        self._session.execute(
            delete(DeliverySimulationConfig).where(
                DeliverySimulationConfig.tenant_id == self._tenant_id, DeliverySimulationConfig.media_buy_id.in_(owned)
            )
        )
        self._session.execute(
            delete(MediaBuy).where(MediaBuy.tenant_id == self._tenant_id, MediaBuy.media_buy_id.in_(ids))
        )

    # ------------------------------------------------------------------
    # Cross-tenant queries (for system-level schedulers)
    # ------------------------------------------------------------------

    @staticmethod
    def get_all_by_statuses(session: Session, statuses: Collection[PersistedMediaBuyStatus]) -> list[MediaBuy]:
        """Get media buys across ALL tenants filtered by status.

        This is a system-level query for schedulers that need to process
        media buys regardless of tenant. Not tenant-scoped.

        Takes the enum, not strings. A ``list[str]`` parameter let a caller spell the
        same set of states a second time, next to the enum set it already had, and the
        two drifted apart in silence — adding a member to one left the other behind.
        ``PersistedMediaBuyStatus`` is a ``StrEnum``, so members bind against the
        ``String`` column exactly as the bare strings did.

        Rows come back in ``media_buy_id`` order. A dropped connection stops the
        sweep at a known buy, and the buys before it in that order are the ones
        whose flips the summary reports as lost.
        """
        return list(
            session.scalars(select(MediaBuy).where(MediaBuy.status.in_(statuses)).order_by(MediaBuy.media_buy_id)).all()
        )
