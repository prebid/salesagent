"""Create Media Buy tool implementation.

Handles media buy creation including:
- Product selection and validation
- Package configuration with pricing
- Creative assignment
- Ad server order provisioning
- Budget validation
"""

import logging
import secrets
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NoReturn, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from src.adapters.base import AdServerAdapter
    from src.core.adapter_product import PublishedOffer
    from src.core.adapter_types import Placement, Plan, ProductConfig
    from src.core.database.models import MediaPackage as DBMediaPackage
    from src.core.database.repositories.creative import CreativeAssignmentRepository
    from src.core.database.repositories.uow import MediaBuyUoW as _MediaBuyUoWType
    from src.core.format_satisfaction import SelectorResolution

from adcp.types.domains.core.format_id import FormatReferenceStructuredObject as LibraryFormatId
from adcp.types.domains.core.package_format_snapshot import PackageFormatSnapshot as LibraryPackageFormatSnapshot
from adcp.types.legacy import LegacyPackageRequest as AdcpPackageRequest
from pydantic import TypeAdapter, ValidationError
from rich.console import Console

from src.core.adapter_transaction import vendor_transaction
from src.core.creative_assignment_inputs import PackageCreativeInputs, package_creative_inputs
from src.core.database.integrity import is_constraint_violation
from src.core.database.repositories.creative import CLEARED_TO_SERVE
from src.core.database.repositories.media_buy import RequestedPackage
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPBudgetExceededError,
    AdCPBudgetTooLowError,
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPGoneError,
    AdCPIdempotencyExpiredError,
    AdCPIdempotencyInFlightError,
    AdCPInvalidPricingOptionError,
    AdCPInvalidRequestError,
    AdCPMediaBuyNotFoundError,
    AdCPPersistedStateError,
    AdCPProductNotFoundError,
    AdCPProposalNotFoundError,
    AdCPSalesAgentError,
    AdCPTermsRejectedError,
    AdCPValidationError,
    adcp_error_for,
)
from src.core.helpers import enum_value
from src.core.helpers.brand_key import brand_key_parts
from src.core.idempotency_canonical import canonical_request_hash
from src.core.idempotency_policy import DEFAULT_REPLAY_TTL
from src.core.idempotency_replay import raise_on_payload_conflict
from src.core.tools._adapter_booking import (
    activate_placements,
    booking_plan_hash,
    execute_bookings,
    plan_bookings,
    retain_unreleased_placements,
    uncertain_placements,
)
from src.core.tools._creative_delivery import deliver_booked_creatives
from src.core.tools._creative_trafficking import (
    _get_creative_ids,
    _named_creative_ids,
    _pre_validate_package_creatives,
    _read_for_push,
    _validate_creatives_before_adapter_call,
)

logger = logging.getLogger(__name__)
console = Console()


# Tool-specific imports
from dataclasses import dataclass
from enum import StrEnum
from functools import partial

from sqlalchemy.exc import SQLAlchemyError

from src.adapters.base import AdapterCreateRequest
from src.core.audit_logger import get_audit_logger
from src.core.context_manager import get_context_manager
from src.core.database.models import CurrencyLimit, MediaBuy, PersistedMediaBuyStatus
from src.core.helpers import log_tool_activity
from src.core.helpers.adapter_helpers import get_adapter
from src.core.helpers.creative_helpers import (
    process_and_upload_package_creatives,
)
from src.core.helpers.pricing_helpers import package_volume, pricing_info_for
from src.core.logging_config import log_safe
from src.core.product_conversion import convert_pricing_option_to_adcp, convert_product_model_to_schema
from src.core.resolved_identity import AccountIdentity, ResolvedIdentity, identity_of
from src.core.schemas import (
    CreateMediaBuyRequest,
    CreateMediaBuyResult,
    CreateMediaBuySubmitted,
    CreateMediaBuySuccess,
    FormatId,
    FormatKey,
    MediaPackage,
    Package,
    PackageRequest,
    Product,
    Targeting,
)
from src.core.tools._media_buy_status import resolve_canonical_status, seller_valid_actions
from src.core.tools._media_buy_transitions import resolve_flight_window_status
from src.core.tools.financial_validation import (
    raise_if_validation_failed,
    validate_budget_positive,
    validate_max_daily_package_spend,
    validate_min_package_budget,
)

# Import get_product_catalog from main (after refactor)
from src.core.validation_helpers import (
    PACKAGES_FIELD,
    format_validation_error,
    package_field_path,
    refuse_duplicate_catalog_types,
    refuse_inverted_flight,
    run_async_in_sync_context,
)
from src.core.webhook_validator import (
    reject_unsafe_webhook_registration_url,
    webhook_url_for_log,
)
from src.core.webhooks.registration import accept_push_notification_config
from src.services.activity_feed import activity_feed
from src.services.targeting_capabilities import (
    booked_property_list_advisories,
    raise_if_property_targeting_violations,
    refuse_ambiguous_bidding,
    refuse_invalid_package_overlays,
    refuse_unapplied_request_fields,
    refuse_unsupported_package_members,
    unapplied_fields,
    validate_property_targeting_allowed,
)

# --- Helper Functions ---


# NOTE: _sanitize_package_status() removed in the pinned SDK migration
# Package.status enum was replaced with Package.paused boolean field
# See: the pinned SDK changelog


def _advertised_reporting_frequencies(products: Sequence[Any]) -> set[str]:
    """The reporting cadences EVERY one of *products* advertises.

    ``core/reporting-webhook.json`` scopes its ``reporting_frequency`` MUST to "all
    products in the media buy", so the admissible set is the INTERSECTION rather than the
    union: a cadence one product supports and another does not is not deliverable for the
    buy as a whole.

    Reads each row's advertised value through
    :func:`~src.core.product_conversion.default_reporting_capabilities` when the row stores
    NULL, because that is what ``get_products`` SERVES for such a row
    (``products.reporting_capabilities`` is nullable, ``models.py:448``). Reading the raw
    column instead would let the refusal name a different set from the one the buyer was
    shown, which is the divergence class that produced salesagent-8qela.171 in the first
    place.

    An empty product list yields the empty set, so a buy naming no resolvable product
    refuses every cadence -- but that case is already refused upstream by the
    missing-product check, which runs first precisely so this cannot be the error a buyer
    sees.
    """
    per_product = [
        {str(f) for f in _served_reporting_capability(product, "available_reporting_frequencies")}
        for product in products
    ]
    return set.intersection(*per_product) if per_product else set()


def _served_reporting_capability(product: Any, name: str) -> list[Any]:
    """One list of *product*'s ``reporting_capabilities``, as ``get_products`` serves it.

    The stored document's value, or -- for a row that stores NULL -- the default
    :func:`~src.core.product_conversion.default_reporting_capabilities` serves it with. A refusal
    graded against anything else would name a different set from the one the buyer was shown.
    """
    from src.core.product_conversion import default_reporting_capabilities

    stored = getattr(product, "reporting_capabilities", None)
    return list((stored.get(name) if stored else getattr(default_reporting_capabilities(), name)) or ())


def _refuse_committed_metrics_beyond_product(index: int, package: PackageRequest, product: Any) -> None:
    """Refuse a proposed ``committed_metrics`` entry the package's product does not offer.

    media-buy/package-request.json ``committed_metrics``: "each ``scope: standard`` entry's
    ``metric_id`` MUST be in the product's ``available_metrics``, and each ``scope: vendor``
    entry's ``(vendor, metric_id)`` MUST appear in the product's ``vendor_metrics`` -- sellers
    SHOULD reject with ``TERMS_REJECTED`` and reference the offending entry when the proposal
    exceeds product capability." A vendor metric is identified by
    ``(vendor.domain, vendor.brand_id, metric_id)``, the tuple the pin names canonical.
    """
    standard = sorted(enum_value(m) for m in _served_reporting_capability(product, "available_metrics"))
    vendor = {
        (*brand_key_parts(m["vendor"]), m["metric_id"]) for m in _served_reporting_capability(product, "vendor_metrics")
    }
    for position, entry in enumerate(package.committed_metrics or ()):
        metric_id = enum_value(entry.metric_id)
        if entry.scope == "standard":
            if metric_id in standard:
                continue
            accepted: list[str] | None = standard
        else:
            if (*brand_key_parts(entry.vendor), metric_id) in vendor:
                continue
            accepted = None
        raise AdCPTermsRejectedError(
            details=CapabilityRefusalDetails(
                capability="committed_metrics",
                product_id=package.product_id,
                rejected_value=metric_id,
                accepted_values=accepted,
            ),
            field=package_field_path(f"committed_metrics[{position}]", index),
        )


def _persist_booking_assignments(
    repository: "CreativeAssignmentRepository",
    media_buy_id: str,
    principal_id: str,
    package_ids: Sequence[str],
    inputs: Sequence[PackageCreativeInputs],
) -> None:
    """Store the reviewed assignments with their seller packages before any vendor booking."""
    for package_id, package in zip(package_ids, inputs, strict=True):
        for inline, terms in ((False, package.library), (True, package.inline)):
            repository.replace_for_package(
                media_buy_id=media_buy_id,
                package_id=package_id,
                principal_id=principal_id,
                assignments=terms,
                inline=inline,
            )


_PACKAGE_FORMAT_SNAPSHOTS: TypeAdapter[list[LibraryPackageFormatSnapshot]] = TypeAdapter(
    list[LibraryPackageFormatSnapshot]
)


def _package_format_snapshots(
    selector: "SelectorResolution | None",
    *,
    product_id: str | None,
) -> tuple[LibraryPackageFormatSnapshot, ...]:
    """The snapshot tuple one package records, from the resolution that admitted it.

    ONE spelling for BOTH persistence sites -- the parked-buy write and the executed-buy
    write -- because they record the same thing from the same source and a second
    construction would be a second chance to record it differently. The parked path is
    work item C7's, reached later than the auto path and for the same reason
    (``core/package.json``: a package "MUST retain and return this checklist").

    One snapshot per declaration the winning arm selected: ``core/package.json``'s "Each
    entry is a PackageFormatSnapshot of the selected effective Product format declaration",
    and two ``format_option_refs`` select two.

    Empty when the selector selected nothing: a product narrowing neither arm, or a
    request naming no selector. The caller turns that into an ABSENT field rather than an
    empty array, which is what ``formats_to_provide``'s ``minItems: 1`` requires.
    """
    from src.core.format_resolver import package_format_snapshot

    if selector is None or product_id is None:
        return ()
    return tuple(package_format_snapshot(declaration, product_id=product_id) for declaration in selector.selection)


def _legacy_formats_to_provide(
    snapshots: Sequence[LibraryPackageFormatSnapshot],
    request_package: AdcpPackageRequest | PackageRequest | None,
) -> list[LibraryFormatId] | None:
    """The deprecated ``format_ids_to_provide`` for a package. Derived, not echoed (C7).

    ``core/package.json`` makes this field a projection of its canonical sibling --
    "Legacy named-format projection of ``formats_to_provide`` retained for older 3.x
    peers. New sellers emit canonical ``formats_to_provide`` declarations" -- so where the
    package HAS a canonical snapshot, the snapshot is the source and
    ``format_resolver.snapshot_legacy_arm`` reads the seller-asserted ``v1_format_ref``
    off it. That read is the only legal v2 -> v1 direction
    (``registries/v1-canonical-mapping.json``), and a snapshot asserting no reference
    projects to nothing, so the array is then ABSENT rather than invented.

    WHAT THIS REPLACES, and why it was wrong rather than merely different: the field was
    ``format_ids_to_provide=package.format_ids`` -- the buyer's own request arm, echoed
    back. Two consequences, both measurable from the response alone. A buyer naming only a
    canonical route received NOTHING on a field whose absence the pin gives a defined
    meaning to (``format_ids_pending``: "Absence means legacy readiness was not reported
    and MUST NOT be interpreted as full coverage"); and a buyer naming the legacy route
    received its own input back, so the field could not disagree with the request and
    therefore graded nothing about what the seller selected.

    THE DEPRECATED LANE KEEPS THE RECORDED ARM. A product that narrows only ``format_ids``
    selects no canonical declaration, so there is no snapshot to project and the buyer's
    own references are what the package is for -- which the epic's charter permits
    precisely here: "acceptance and recording are the only places ``format_id`` survives
    as an input".
    """
    from src.core.format_resolver import snapshot_legacy_arm

    if snapshots:
        return list(snapshot_legacy_arm(snapshots)) or None
    return getattr(request_package, "format_ids", None)


def _requested_package(
    request: PackageRequest,
    snapshots: Sequence[LibraryPackageFormatSnapshot],
    *,
    package_id: str,
    pricing_info: dict[str, Any] | None,
    paused: bool,
    product_arms: tuple[list[Any], list[Any]],
    connection_id: str,
    booked_version_id: int,
) -> RequestedPackage:
    """What one package's row records, on either create path.

    The two format checklists are derived here once, from the snapshots of the declaration the
    package's selector selected. ``minItems: 1`` on ``formats_to_provide`` is why an empty
    selection records None.

    A package that selected nothing records *product_arms*, the product's ``(format_options,
    format_ids)`` at create, as its booked contract instead (``format_resolver
    .booked_format_contract``): create_media_buy.mdx (v3.2.7) "validation and serving use the
    package-time contract, never mutable Product discovery". It stays on the row, so the
    wire's ``formats_to_provide`` does not list every format of the product.
    """
    from src.core.format_resolver import booked_contract_record, format_contract

    format_options, format_ids = product_arms
    return RequestedPackage(
        package_id=package_id,
        request=request,
        pricing_info=pricing_info,
        connection_id=connection_id,
        booked_version_id=booked_version_id,
        paused=paused,
        formats_to_provide=list(snapshots) or None,
        format_ids_to_provide=_legacy_formats_to_provide(snapshots, request),
        booked_format_contract=None
        if snapshots
        else booked_contract_record(format_contract(format_options=format_options, format_ids=format_ids)),
    )


def _determine_media_buy_status(
    manual_approval_required: bool,
    has_creatives: bool,
    creatives_approved: bool,
    start_time: datetime,
    end_time: datetime,
    now: datetime | None = None,
) -> PersistedMediaBuyStatus:
    """Centralized media buy status determination logic.

    Status Priority (highest to lowest) - ALL SPEC-COMPLIANT:
    1. completed: Past end date
    2. pending_creatives: Missing creatives or unapproved creatives
    3. pending_start: Manual approval required OR scheduled for future start
    4. active: Currently delivering (has creatives, approved, within flight dates)
    5. paused: (Reserved for future use - not currently returned)

    Internal states mapped to spec statuses:
    - "needs_creatives" → pending_creatives (missing or unapproved creatives)
    - "pending_approval" → pending_start (awaiting manual approval)
    - "ready" → pending_start (scheduled for future start)

    Args:
        manual_approval_required: Whether the media buy requires manual approval
        has_creatives: Whether creatives have been assigned
        creatives_approved: Whether all assigned creatives are approved
        start_time: Campaign start datetime
        end_time: Campaign end datetime
        now: Current time (defaults to datetime.now(UTC))

    Returns:
        The persisted-vocabulary member the flight window and creative state imply.
        Returning the member rather than its spelling is what lets the caller hand it
        straight to the repository: a string would have to be coerced back, one frame
        from the door that coerces it again.
    """
    if now is None:
        now = datetime.now(UTC)

    # Priority 1: Completed (past end date - check first to avoid false pending states)
    if now > end_time:
        return PersistedMediaBuyStatus.COMPLETED

    # Priority 2: Pending creatives (missing or unapproved creatives block delivery)
    # This is distinct from pending_start: the buy is otherwise ready, but creatives
    # need to be assigned/approved before it can go active.
    if not has_creatives or not creatives_approved:
        return PersistedMediaBuyStatus.PENDING_CREATIVES

    # Priority 3: Pending start (manual approval required or scheduled for future)
    if manual_approval_required or now < start_time:
        return PersistedMediaBuyStatus.PENDING_START

    # Priority 4: Active (currently delivering - all conditions met)
    return PersistedMediaBuyStatus.ACTIVE


def _resolve_package_selectors(
    req: CreateMediaBuyRequest,
    declared_format_arms: dict[str, tuple[list[Any], list[Any]]],
    declared_inventory: dict[str, tuple[list[Any], list[Any] | None]],
    tenant_id: str,
) -> dict[int, "SelectorResolution"]:
    """Resolve every package's format selector, and refuse before any state is persisted.

    HERE, beside :func:`_pre_validate_package_creatives`, because it is the same kind of
    obligation and that function's docstring already states the rule both of them serve:
    "the same buyer input is rejected identically ... regardless of the tenant's approval
    mode, BEFORE any media-buy state is persisted". The selector gate used to run after
    both approval branches had returned, so it held only auto-approval tenants to the
    product's declarations (salesagent-gz86t).

    ONE CALL for both arms. ``media-buy/package-request.json``'s "Format selector contract
    (normative)" states four receiver steps with no approval-mode condition, and
    ``core/product-format-declaration.json`` makes the closed set "rejected at
    create_media_buy regardless of preference" -- so resolving per approval mode would be
    two spellings of one question, which is what the satisfaction function exists to
    prevent.

    RETURNS THE RESOLUTIONS, keyed by package index, so the package loop can read what was
    selected instead of asking again. That is work item C6's rule -- the projection is
    recorded where it was decided -- applied to the decision as well as to its output: a
    second resolution could disagree with the one that admitted the request.

    Args:
        req: the buyer's request; its packages carry the selector arms.
        declared_format_arms: per product_id, the ``(format_options, format_ids)``
            documents the product AUTHORED, captured while its row was attached.
        declared_inventory: per product_id, the stored ``placements`` documents and the
            ``publisher_properties`` its coverage is sliced by
            (``format_satisfaction.coverage_publishers``), for the pin's coverage rule: the
            selected format set must cover every included placement, and for a
            multi-publisher product without placements every publisher's slice
            (``docs/creative/formats.mdx`` § Matching and satisfaction).
        tenant_id: whose catalogue a package's deprecated ``format_ids`` are looked up in,
            so their projection reads the served declaration as a creative's does. Fetched
            only when some package names one: no other route reads it.

    Raises:
        AdCPConflictingSelectorsError: co-present routes resolved and selected different
            product options. The pointer names the PACKAGE, which is what
            ``enums/error-code.json`` asks for on this code.
        AdCPCapabilityNotSupportedError: a route failed to resolve, a single resolved
            route selected nothing, or the selected declaration leaves an included
            placement uncovered. The pointer names the ARM the verdict came from.
    """
    from src.core.format_resolver import seller_format_catalogue
    from src.core.format_satisfaction import (
        canonical_refusal,
        conflicting_selectors,
        resolve_routes,
        selector_routes,
    )

    references = [reference for pkg in req.packages or [] for reference in pkg.format_ids or []]
    catalogue = seller_format_catalogue(tenant_id, references=references) if references else []
    resolutions: dict[int, SelectorResolution] = {}
    for pkg_index, pkg in enumerate(req.packages or []):
        # A package naming a product this tenant does not hold is already refused above by
        # AdCPProductNotFoundError over the same map, so an absent entry here cannot be a
        # missing product -- it is a product the catalogue read excluded, which imposes no
        # declarations to grade against.
        declarations, legacy_catalog = declared_format_arms.get(pkg.product_id or "", ([], []))
        placements, publishers = declared_inventory.get(pkg.product_id or "", ([], None))
        selector = resolve_routes(
            selector_routes(
                format_kind=pkg.format_kind,
                format_option_refs=pkg.format_option_refs,
                params=pkg.params,
                format_ids=pkg.format_ids,
                catalogue=catalogue,
            ),
            declarations,
            legacy_catalog=legacy_catalog,
            placements=placements,
            publishers=publishers,
        )
        if selector.conflicting:
            raise conflicting_selectors(
                selector,
                field=f"{PACKAGES_FIELD}[{pkg_index}]",
                product_id=pkg.product_id,
                package_index=pkg_index + 1,
            )
        verdict = selector.refused
        # BOTH LANES answer here, the deprecated one included. ``media-buy/package-request.json``
        # @ 3.2.7, "Format selector contract (normative)": "A single resolved route that does
        # not satisfy the product is rejected with ``UNSUPPORTED_FEATURE``", and a legacy
        # ``format_id`` that cannot be normalized takes the same code. A product declaring
        # only ``format_ids`` is still a product the route has to satisfy, so a legacy
        # reference outside its set is that refusal. The deprecated lane used to be skipped
        # here and answered VALIDATION_ERROR by the package loop, which the contract leaves
        # no room for.
        if verdict is not None:
            assert verdict.field is not None, "a selector refusal names a package field: its route's, or product_id"
            raise canonical_refusal(
                verdict,
                field=package_field_path(verdict.field, pkg_index),
                product_id=pkg.product_id,
            )
        resolutions[pkg_index] = selector
    return resolutions


async def _traffic_booking(
    uow: "_MediaBuyUoWType",
    identity: ResolvedIdentity,
    media_buy_id: str,
    adapters: Mapping[str, "AdServerAdapter[Any]"],
    plans: Mapping[str, "Plan"] | None,
    placements: list["Placement"],
    packages: Sequence[MediaPackage],
    carriers: dict,
    package_owners: Mapping[str, str],
) -> datetime | None:
    """Execute the approved plans, traffic assignments and activate inside the caller's transaction."""
    assert uow.placements is not None
    if plans is not None:
        execute_bookings(
            uow.placements,
            adapters,
            plans,
            placements,
            identity=identity,
            media_buy_id=media_buy_id,
            package_owners=package_owners,
        )
    booked = uow.placements.list_for_buy(media_buy_id) if plans is not None else placements
    await deliver_booked_creatives(identity, media_buy_id, booked, adapters, carriers, uow=uow)
    await activate_placements(booked, adapters, packages)
    return min((p.creative_deadline for p in placements if p.creative_deadline is not None), default=None)


def _booking_connections(
    uow: "_MediaBuyUoWType",
    identity: ResolvedIdentity,
    product_ids: Sequence[str],
    inputs: Mapping[str, "PublishedOffer"],
) -> tuple[dict[str, str], dict[str, "AdServerAdapter[Any]"], dict[str, str], dict[str, "ProductConfig"]]:
    """Select explicit product owners before constructing their detached adapters."""
    from src.adapters import decode_connection_config

    assert uow.connections is not None
    owners = {}
    adapters = {}
    adapter_keys = {}
    configs = {}
    for index, product_id in enumerate(product_ids):
        if product_id not in inputs:
            raise _stored_error("product_version", product_id=product_id)
        memberships = tuple(inputs[product_id].connections)
        if not memberships:
            raise AdCPConfigurationError(
                field=package_field_path("product_id", index), details=ConfigurationDetails(product_id=product_id)
            )
        if len(memberships) != 1:
            raise AdCPCapabilityNotSupportedError(
                field=package_field_path("product_id", index), details=CapabilityRefusalDetails(product_id=product_id)
            )
        owner = owners[product_id] = memberships[0]
        if owner not in adapters:
            connection = uow.connections.get_snapshot(owner, decode_config=decode_connection_config)
            adapters[owner] = get_adapter(identity, connection)
            adapter_keys[owner] = connection.adapter_key
        try:
            configs[product_id] = inputs[product_id].config_for(owner, adapter_keys[owner])
        except ValidationError as error:
            location = error.errors(include_input=False, include_context=False, include_url=False)[0]["loc"]
            raise AdCPConfigurationError(
                field=str(location[0]) if location else "product_config",
                details=ConfigurationDetails(product_id=product_id),
                internal_detail=error,
            ) from error
    return owners, adapters, adapter_keys, configs


class ApprovalOutcome(StrEnum):
    """What an approval attempt did to the media buy."""

    EXECUTED = "executed"
    HELD_PENDING_CREATIVES = "held_pending_creatives"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"


@dataclass(frozen=True)
class ApprovalResult:
    """The outcome of an approval, and the row state it produced.

    Replaces ``tuple[bool, str | None]``. The tuple could say "it worked" but not
    what state the buy reached, so every caller re-read the row to find out — and
    three callers then wrote their own answer over the one the callee had just
    committed. Carrying the state back is what lets a route render a flash and a
    webhook without touching the row, which is the whole point: a route that never
    reads the buy after the call cannot read a detached one.

    ``confirmed_at`` and ``revision`` are carried because the webhook envelope
    publishes both.

    ``error`` is the typed error the approval stopped on, the one carrier for what went
    wrong: a refusal before booking is the same object a create answers the buyer with, so
    the seller reads its code, ``field`` and ``details.problems`` as the buyer would. A held
    buy carries the INVALID_STATE naming each creative holding it. Its cause, when one was
    caught, is ``error.internal_detail``.
    """

    outcome: ApprovalOutcome
    status: PersistedMediaBuyStatus | None = None
    revision: int | None = None
    confirmed_at: datetime | None = None
    error: AdCPSalesAgentError[Any] | None = None

    @property
    def ok(self) -> bool:
        """True when the adapter ran and the buy reached its post-approval status."""
        return self.outcome is ApprovalOutcome.EXECUTED

    @classmethod
    def failed(cls, error: AdCPSalesAgentError[Any]) -> "ApprovalResult":
        return cls(outcome=ApprovalOutcome.FAILED, error=error)


def _approval_error(exc: Exception) -> AdCPSalesAgentError[Any]:
    """*exc* as an approval's error: a typed one as itself, anything else as the ad-server failure, carrying it."""
    return exc if isinstance(exc, AdCPSalesAgentError) else AdCPAdapterError(internal_detail=exc)


def _mark_approval_failed(
    tenant_id: str,
    media_buy_id: str,
    error: AdCPSalesAgentError[Any],
    *,
    accepted: Sequence["Placement"] = (),
) -> ApprovalResult:
    """Commit seller failure and any reconciliation evidence after the vendor transaction unwinds."""
    from src.core.database.repositories.uow import MediaBuyUoW

    try:
        with MediaBuyUoW(tenant_id) as uow:
            assert uow.media_buys is not None
            buy = uow.media_buys.fail_booking_approval(media_buy_id)
            if buy is not None:
                _finish_approval_task(uow, buy, error=error, accepted=accepted)
    except SQLAlchemyError:
        # Narrow deliberately. A broad except here swallowed a NameError once and
        # reported it as an ad-server failure, which is a lie the caller cannot see
        # through: only a database problem is worth continuing past, and anything
        # else is a defect in this function that must not be disguised as one in
        # the adapter.
        logger.exception(log_safe(f"[APPROVAL] could not record FAILED for {media_buy_id}"))
    return ApprovalResult.failed(error)


def _stored_error(field: str | None, cause: BaseException | None = None, **entity: str) -> AdCPPersistedStateError:
    """A stored buy or package the approval cannot replay: which one (*entity*), the stored *field* at fault, the *cause*.

    CONFIGURATION_ERROR, a seller-side store defect the buyer can neither supply nor correct:
    the shape ``media_buy_delivery`` refuses a package's missing pricing terms with.
    """
    return AdCPPersistedStateError(details=ConfigurationDetails(**entity), field=field, internal_detail=cause)


def _approval_package_order(
    rows: list["DBMediaPackage"], raw_request: Mapping[str, Any], media_buy_id: str
) -> list["DBMediaPackage"]:
    """Replay the accepted request order, including older requests without seller package IDs."""
    raw_packages = raw_request.get("packages")
    if len(rows) == 1 and not raw_packages:
        return rows
    if not isinstance(raw_packages, list) or len(raw_packages) != len(rows):
        raise _stored_error("packages", media_buy_id=media_buy_id)

    remaining = {row.package_id: row for row in rows}
    ordered = []
    for package in raw_packages:
        if not isinstance(package, dict):
            raise _stored_error("packages", media_buy_id=media_buy_id)
        package_id = package.get("package_id")
        if package_id is None:
            # Historical requests identify packages by the buyer's product. An
            # ambiguous match cannot establish which terms belong on which line.
            matches = [
                row.package_id
                for row in remaining.values()
                if package.get("product_id") and row.package_config.get("product_id") == package["product_id"]
            ]
            if len(matches) != 1:
                raise _stored_error("packages", media_buy_id=media_buy_id)
            package_id = matches[0]
        if not isinstance(package_id, str) or package_id not in remaining:
            raise _stored_error("packages", media_buy_id=media_buy_id)
        ordered.append(remaining.pop(package_id))
    return ordered


def _media_buy_not_found(media_buy_id: str) -> AdCPMediaBuyNotFoundError:
    """The approval's buy has no row."""
    return AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))


def _approved_creation_response(
    uow: "_MediaBuyUoWType", buy: "MediaBuy", *, sandbox: bool | None
) -> CreateMediaBuySuccess:
    """The committed approval artifact, from stored request/package/assignment facts.

    No live product substitutes for a booked snapshot. The receiving Package model
    ignores storage-only keys; its budget comes from the seller's recorded column.
    """
    assert uow.media_buys is not None
    assert uow.assignments is not None
    raw_request = buy.raw_request or {}
    rows = _approval_package_order(uow.media_buys.get_packages(buy.media_buy_id), raw_request, buy.media_buy_id)
    requested = raw_request.get("packages") or []
    packages = []
    for index, package in enumerate(rows):
        archived = requested[index] if requested else {}
        terms = uow.assignments.get_terms_for_package(
            media_buy_id=buy.media_buy_id, package_id=package.package_id, principal_id=buy.principal_id
        )
        packages.append(
            Package.model_validate(
                {
                    **archived,
                    **(package.package_config or {}),
                    "package_id": package.package_id,
                    "budget": package.budget,
                    "creative_assignments": list(terms.library + terms.inline) or None,
                }
            )
        )
    wire_status = resolve_canonical_status(buy, datetime.now(UTC).date())
    return CreateMediaBuySuccess.sync_success(
        media_buy_id=buy.media_buy_id,
        packages=packages,
        confirmed_at=buy.confirmed_at,
        revision=buy.revision,
        media_buy_status=wire_status,
        valid_actions=seller_valid_actions(wire_status),
        creative_deadline=buy.creative_deadline,
        name=buy.name,
        sandbox=sandbox,
    )


def _finish_approval_task(
    uow: "_MediaBuyUoWType",
    buy: "MediaBuy",
    *,
    identity: ResolvedIdentity | None = None,
    error: AdCPSalesAgentError[Any] | None = None,
    accepted: Sequence["Placement"] = (),
) -> None:
    """Store the terminal result with the buy and notify its original buyer task after commit."""
    from src.core.database.repositories.uow import WorkflowUoW
    from src.core.schemas._base import AdcpErrorResponse

    workflows = uow.join(WorkflowUoW).workflows
    assert workflows is not None and uow.media_buys is not None
    outstanding: list[Placement] = []
    if error is not None:
        _, outstanding = uncertain_placements(error, accepted)
        assert uow.placements is not None
        retain_unreleased_placements(uow.placements, outstanding)
    step = workflows.get_booking_approval(buy.media_buy_id, buy.principal_id, account_id=buy.account_id)
    if step is None:
        return
    status = "failed" if error is not None else "completed"
    if outstanding:
        workflows.record_unreleased_placements(step.step_id, outstanding)
    if step.step_type == "booking_plan_review":
        step.status = status
        return
    if error is None:
        assert identity is not None
        workflows.record_result(step.step_id, _approved_creation_response(uow, buy, sandbox=identity.sandbox_echo))
    else:
        workflows.record_result(step.step_id, AdcpErrorResponse.of(error), status=status, error_message=error.message)
    uow.media_buys.after_commit(
        partial(get_context_manager().notify_workflow_step, step.step_id, tenant_id=buy.tenant_id),
        label="notify media buy approval outcome",
    )


def execute_approved_media_buy(
    media_buy_id: str,
    tenant_id: str,
    *,
    approved_by: str | None = None,
    approved_at: datetime | None = None,
) -> ApprovalResult:
    """Rebuild the approved booking from stored terms and run the shared placement path."""

    from src.core.database.repositories import MediaBuyUoW

    logger.info(log_safe(f"[APPROVAL] Executing adapter creation for approved media buy {media_buy_id}"))

    adapter_ran = False
    placements = []

    try:
        # Load tenant and set context — single UoW for all reads
        with MediaBuyUoW(tenant_id) as uow:
            # FIXME(#1119): raw session usages below should migrate to repository methods
            assert uow.session is not None
            session = uow.session
            assert uow.media_buys is not None and uow.assignments is not None
            uow.media_buys.lock_revision(media_buy_id)
            media_buy = uow.media_buys.get_by_id(media_buy_id)

            if not media_buy:
                logger.error(f"[APPROVAL] Media buy {media_buy_id} not found")
                return ApprovalResult.failed(_media_buy_not_found(media_buy_id))

            # THE creative gate. One gate, before the adapter runs, tenant-scoped by
            # the repository's own tenant_id rather than by whatever predicate the
            # caller remembered. Three routes previously open-coded this and the
            # three disagreed — on tenant scoping, on whether `active` counts as
            # cleared, and on what an empty assignment list means.
            unapproved = uow.assignments.unapproved_creative_ids(media_buy_id)
            if unapproved:
                logger.info(
                    log_safe(f"[APPROVAL] Media buy {media_buy_id} held: {len(unapproved)} creative(s) not approved")
                )
                if media_buy.status not in {
                    PersistedMediaBuyStatus.PENDING_APPROVAL,
                    PersistedMediaBuyStatus.PENDING_CREATIVES,
                }:
                    return ApprovalResult.failed(AdCPGoneError(details=InvalidStateDetails(media_buy_id=media_buy_id)))
                held = uow.media_buys.update_status(
                    media_buy_id,
                    PersistedMediaBuyStatus.PENDING_CREATIVES,
                    approved_at=approved_at,
                    approved_by=approved_by,
                )
                from src.core.database.repositories.uow import WorkflowUoW

                workflow = uow.join(WorkflowUoW).workflows
                assert workflow is not None
                original = workflow.get_booking_approval(media_buy_id, media_buy.principal_id)
                if original is not None:
                    original.status = "approved"
                return ApprovalResult(
                    outcome=ApprovalOutcome.HELD_PENDING_CREATIVES,
                    status=PersistedMediaBuyStatus.PENDING_CREATIVES,
                    revision=held.revision if held else None,
                    confirmed_at=held.confirmed_at if held else None,
                    # INVALID_STATE, "Operation is not permitted for the resource's current
                    # status": each creative holding the buy, in the shape the create gate
                    # names a creative in a terminal state with.
                    error=AdCPGoneError(
                        details=InvalidStateDetails(
                            problems=[ErrorProblem(subject_type="creative", subject_id=cid) for cid in unapproved]
                        )
                    ),
                )

            # The buy's account, read off the row while the session is open (the row
            # detaches when this block commits); the executor acts on it below.
            buy_account_id = media_buy.account_id

            # ``account`` is resolved from the PERSISTED ROW, never synthesised:
            # MediaBuy.account_id is what the boundary resolved this buy's reference to,
            # so it is the same account. A row with no account_id is a seller-side store
            # defect and is refused (No Quiet Failures), not given a stand-in; the
            # census of such rows is a ticket question, not a code path.
            if buy_account_id is None:
                # The buy's id is a fact, so it rides the declared details class;
                # nothing here was caught, so there is no cause to chain.
                raise _stored_error(None, media_buy_id=media_buy_id)

            # Approval replays the terms accepted and stored when the buyer submitted the buy.
            request = AdapterCreateRequest.from_persisted_request(
                media_buy.raw_request,
                total_budget=media_buy.budget or Decimal(0),
            )

            db_packages = uow.media_buys.get_packages(media_buy_id)

            if not db_packages:
                logger.error(f"[APPROVAL] No packages found for media buy {media_buy_id}")
                return ApprovalResult.failed(_stored_error(media_buy_id=media_buy_id, field="packages"))

            # The order the ad server already holds for this buy, when create booked it before
            # the buy was held for its creatives (#1690). Booking again would create a second order.
            from src.core.database.repositories.uow import WorkflowUoW

            db_packages = _approval_package_order(db_packages, media_buy.raw_request, media_buy_id)
            assert uow.placements is not None
            previous = uow.placements.list_for_buy(media_buy_id)
            workflows = uow.join(WorkflowUoW).workflows
            assert workflows is not None
            review = workflows.get_booking_approval(media_buy_id, media_buy.principal_id)
            approved_hash = (review.transaction_details or {}).get("booking_plan_hash") if review is not None else None
            raw_terms = {
                row.package_id: term
                for row, term in zip(db_packages, media_buy.raw_request.get("packages") or (), strict=False)
            }
            approval_currency = media_buy.currency
            starts_asap = media_buy.raw_request.get("start_time") == "asap"
            assert uow.products is not None
            selected_products = {p.booked_version.product_id: p.booked_version for p in db_packages if not previous}
            inputs = {pid: version.terms for pid, version in selected_products.items()}
            packages: list[MediaPackage] = []
            package_pricing_info: dict[str, dict[str, Any]] = {}

            for db_pkg in [] if previous else db_packages:
                try:
                    package_config = dict(db_pkg.package_config)
                    # package_id is stored on the MediaPackage model, not in package_config (AdCP spec)
                    package_id = db_pkg.package_id
                    product_id = package_config.get("product_id")

                    if not product_id:
                        logger.error(f"[APPROVAL] Package {package_id} missing product_id")
                        return ApprovalResult.failed(_stored_error(package_id=package_id, field="product_id"))

                    # Load product to get name, delivery_type, format_ids
                    product = selected_products.get(product_id)

                    if not product:
                        logger.error(f"[APPROVAL] Product {product_id} not found for package {package_id}")
                        return ApprovalResult.failed(
                            AdCPProductNotFoundError(
                                details=ProductRefDetails(product_id=product_id, package_id=package_id)
                            )
                        )

                    # The package's own budget (the typed column both package writers fill)
                    # at the unit price of the pricing option it selected (the pricing_info
                    # stored when the request was validated): the rule the create path
                    # applies, so an approved buy books what an auto-approved one would.
                    #
                    # Only a create reads that volume. A buy the ad server already holds
                    # (stored_order_id above) runs none, so it needs neither the plan nor
                    # the terms for one, and its carrier's zeros reach no adapter.
                    budget = float(db_pkg.budget) if db_pkg.budget is not None else None
                    cpm, impressions = 0.0, 0
                    if not previous:
                        if budget is None:
                            logger.error(f"[APPROVAL] Package {package_id} missing budget")
                            return ApprovalResult.failed(_stored_error(package_id=package_id, field="budget"))

                        pricing_info = package_config.get("pricing_info")
                        if not pricing_info:
                            logger.error(f"[APPROVAL] Package {package_id} missing pricing_info")
                            return ApprovalResult.failed(_stored_error(package_id=package_id, field="pricing_info"))
                        if "selected_option" not in pricing_info:
                            selected_id = package_config.get("pricing_option_id") or raw_terms.get(package_id, {}).get(
                                "pricing_option_id"
                            )
                            option = next(
                                (opt for opt in product.pricing_options if opt.pricing_option_id == selected_id), None
                            )
                            if option is None:
                                raise _stored_error("pricing_option_id", package_id=package_id)
                            current = _booking_pricing_info(option, pricing_info.get("bid_price"))
                            if any(current.get(key) != value for key, value in pricing_info.items()):
                                raise _stored_error("pricing_info", package_id=package_id)
                            pricing_info = current
                        cpm, impressions = package_volume(budget, pricing_info)
                        package_pricing_info[package_id] = pricing_info

                    # Get targeting_overlay from package_config if present
                    # Fallback to "targeting" key for data written before fix.
                    # Corrupt targeting in package_config (non-dict input, schema drift)
                    # would otherwise surface from the outer ``except Exception`` below as
                    # an opaque message like "'str' object is not a mapping" — admin sees
                    # something cryptic, has to grep the audit log to find which package.
                    # Narrow exception + targeted message gives the approver actionable
                    # context immediately. Abort (not skip) — execute_approved_media_buy
                    # is a mutating operation; silently dropping targeting would ship
                    # a buy without the buyer's intended targeting.
                    targeting_overlay = None
                    targeting_raw = package_config.get("targeting_overlay") or package_config.get("targeting")
                    if targeting_raw:
                        try:
                            targeting_overlay = Targeting(**targeting_raw)
                        except (TypeError, ValidationError) as exc:
                            logger.error(
                                f"[APPROVAL] Failed to reconstruct package {package_id}: "
                                f"targeting_overlay corrupt in package_config: {exc}",
                                exc_info=True,
                            )
                            return ApprovalResult.failed(
                                _stored_error(package_id=package_id, field="targeting_overlay", cause=exc)
                            )

                    # Create MediaPackage object (what adapters expect)
                    # Note: Product model has 'formats' not 'format_ids'
                    if not package_id:
                        logger.error(f"[APPROVAL] Package ID missing for package in media buy {media_buy_id}")
                        return ApprovalResult.failed(_stored_error(media_buy_id=media_buy_id, field="package_id"))

                    delivery_type_str = enum_value(product.delivery_type)

                    # Validate delivery_type is a valid literal
                    if delivery_type_str not in ["guaranteed", "non_guaranteed"]:
                        delivery_type_str = "non_guaranteed"  # Default fallback

                    # A published product may change while this buy awaits approval.
                    # Replay both format arms from the accepted package snapshot.
                    from src.core.format_resolver import booked_format_contract, snapshot_adapter_format_ids

                    recorded = _PACKAGE_FORMAT_SNAPSHOTS.validate_python(package_config.get("formats_to_provide") or [])
                    asserted = snapshot_adapter_format_ids(recorded)
                    # The contract the package was booked on, the one the creative gate below also
                    # holds it to: what it selected, or the product's contract at create when it
                    # selected nothing. Never the product as it is now (create_media_buy.mdx,
                    # v3.2.7: "never mutable Product discovery").
                    contract = booked_format_contract(db_pkg)

                    # Convert formats to FormatId objects with comprehensive validation
                    format_ids_list: list[FormatId] = []
                    # A package that recorded no snapshot (its request named no format
                    # selector) is placed on the product's contract as it was booked: a
                    # profile-linked product's profile arms, and a canonical one the projection
                    # its declarations assert. The product's own ``format_ids`` column is never
                    # read: a row moved onto ``format_options`` has it cleared, so reading it
                    # refused the approval of every such buy as "no valid formats".
                    formats: Sequence[Any] = asserted or ([] if recorded else contract.format_ids)

                    logger.debug(
                        f"[APPROVAL] Converting {len(formats)} formats for package {package_id} "
                        f"from {'the recorded snapshot' if recorded else 'the booked contract'}"
                    )

                    for idx, fmt in enumerate(formats):
                        try:
                            # ``from_attributes=True`` because the two sources are different
                            # CLASSES: the product's arm is JSON-column documents, while the
                            # snapshot's asserted refs are the pinned
                            # ``FormatReferenceStructuredObject``, and pydantic validation is
                            # class-sensitive -- the local ``FormatId`` subclass refuses its
                            # own library parent ("Input should be a valid dictionary or
                            # instance of FormatId"). Reading attributes is the adoption
                            # CLAUDE.md names for exactly this ("a receiving model adopts a
                            # sibling generated class ... never by a dump in the caller"),
                            # and it still accepts a plain document -- measured both ways.
                            validated = FormatId.model_validate(fmt, from_attributes=True)
                            url_str = str(validated.agent_url)
                            if not url_str.startswith(("http://", "https://")):
                                raise ValueError(f"agent_url must be HTTP(S), got: {url_str}")
                            format_ids_list.append(validated)
                        except (ValueError, ValidationError) as e:
                            logger.error(
                                f"[APPROVAL] Failed to reconstruct package {package_id}: "
                                f"Format validation failed at index {idx}: {e}"
                            )
                            return ApprovalResult.failed(
                                _stored_error(package_id=package_id, field=f"format_ids[{idx}]", cause=e)
                            )

                    # A PACKAGE WITH NO FORMAT CONTRACT ON EITHER ARM cannot be placed, and
                    # that is the condition -- not "no legacy references". A canonical-only
                    # package records declarations that assert no ``v1_format_ref``, so
                    # ``format_ids_list`` is legitimately empty while ``recorded`` holds the
                    # whole contract; failing on the legacy arm alone would refuse at approval
                    # time exactly the shape ``core/product.json`` tells new products to
                    # author ("New products MUST author canonical format_options[]").
                    #
                    # Nor is a package that recorded no snapshot on a product that declares
                    # canonical options: its request named no selector, so create recorded
                    # none (``_package_format_snapshots``) and placed it on the product's
                    # declarations with no legacy projection. The approval places it the same.
                    if not format_ids_list and not recorded and not contract.format_options:
                        logger.error(
                            f"[APPROVAL] Failed to reconstruct package {package_id}: "
                            f"Product {product_id} has no valid formats - cannot create media buy"
                        )
                        return ApprovalResult.failed(_stored_error(package_id=package_id, field="format_ids"))

                    # Log conversion results
                    logger.info(
                        f"[APPROVAL] Package {package_id}: {len(format_ids_list)} legacy reference(s) and "
                        f"{len(recorded)} recorded declaration(s)"
                    )

                    media_package = MediaPackage(
                        package_id=package_id,
                        name=package_config.get("name") or product.name,
                        delivery_type=delivery_type_str,
                        cpm=cpm,
                        impressions=impressions,
                        format_ids=cast(list[Any], format_ids_list),
                        # The recorded contract, handed to the adapter as the declarations
                        # themselves. This is what makes the legacy arm above optional.
                        formats_to_provide=list(recorded) or None,
                        targeting_overlay=targeting_overlay,
                        product_id=product_id,
                        budget=budget,
                        # Off the row the pending arm wrote, which is where the buyer's
                        # create-time ask was parked while the buy waited for a human.
                        # An approval replay places the buy on the ad server for the
                        # first time, so this is that ask's only chance to be honoured.
                        paused=bool(package_config.get("paused", False)),
                    )
                    packages.append(media_package)

                    logger.info(
                        f"[APPROVAL] Reconstructed MediaPackage {package_id}: "
                        f"name={media_package.name}, cpm={cpm}, impressions={impressions}"
                    )

                except AdCPSalesAgentError as error:
                    # A typed refusal of the stored package (it recorded no contract) is the error.
                    logger.error(f"[APPROVAL] Failed to reconstruct package {db_pkg.package_id}: {error}")
                    return ApprovalResult.failed(error)
                except ValidationError as ve:
                    logger.error(
                        f"[APPROVAL] Failed to reconstruct package {db_pkg.package_id}: {format_validation_error(ve)}"
                    )
                    return ApprovalResult.failed(_stored_error(package_id=db_pkg.package_id, field=None, cause=ve))
                except Exception as e:
                    logger.error(f"[APPROVAL] Failed to reconstruct package {db_pkg.package_id}: {e}")
                    return ApprovalResult.failed(_stored_error(package_id=db_pkg.package_id, field=None, cause=e))

            # Use start_time/end_time from media_buy (already resolved)
            start_time = media_buy.start_time
            end_time = media_buy.end_time

            # Validate required datetime fields
            if not start_time or not end_time:
                logger.error(f"[APPROVAL] Media buy {media_buy_id} missing required start_time or end_time")
                return ApprovalResult.failed(
                    _stored_error(media_buy_id=media_buy_id, field="start_time" if not start_time else "end_time")
                )

            # Captured while the session is open, because media_buy detaches when this
            # block commits. The RESOLUTION happens after the block closes — see below.
            buy_principal_id = media_buy.principal_id

            logger.info(
                f"[APPROVAL] Calling adapter for {media_buy_id}: "
                f"{len(packages)} packages, start={start_time}, end={end_time}"
            )

            # PRE-VALIDATE: the creatives assigned to the buy, through the gate the create path
            # runs, BEFORE the adapter is called -- so an approval books no order for a buy
            # holding a creative that cannot be trafficked, as a create books none. The
            # packages are reconstructed without creatives, so the gate is handed copies naming
            # each package's assigned ones; the adapter keeps the packages as they were.
            assert uow.assignments is not None
            reviewed_assignments = {
                package.package_id: uow.assignments.get_terms_for_package(
                    media_buy_id=media_buy_id, package_id=package.package_id, principal_id=buy_principal_id
                )
                for package in packages
            }
            assigned_ids: dict[str, list[str]] = {}
            for assignment in uow.assignments.get_by_media_buy(media_buy_id):
                assigned_ids.setdefault(assignment.package_id, []).append(assignment.creative_id)
            gate_packages = [
                package.model_copy(update={"creative_ids": assigned_ids.get(package.package_id)})
                for package in packages
            ]
            # The creatives as the gate read them, per package: the adapter's check below is
            # handed them, and so is its upload after booking. Nothing reads the rows again.
            from src.core.tools._creative_trafficking import _AssignedPackage

            stored_gate = [
                _AssignedPackage(
                    row.package_id, row.package_config.get("product_id"), assigned_ids.get(row.package_id, [])
                )
                for row in db_packages
            ]
            carriers = _validate_creatives_before_adapter_call(
                stored_gate,
                tenant_id,
                buy_principal_id,
                session=session,
                stored={db_pkg.package_id: db_pkg for db_pkg in db_packages},
            )

        # Resolution from stored ids: this job acts as the buy's owner, on the buy's
        # account (refused above if the row has none). Resolved HERE, after the unit above
        # has closed, because identity_of opens its own sessions (TenantContext.load,
        # get_principal_by_id, and the account read when one is named) and
        # get_db_session() yields the THREAD-SCOPED session with no nesting refcount — so
        # calling it inside the block left the outer unit holding a closed session, and
        # anything it wrote afterwards committed on its own transaction or not at all
        # (GH #1644). Only the two ids cross the boundary, which is why the capture above
        # is separate from this line.
        identity = identity_of(tenant_id, buy_principal_id, buy_account_id)
        if previous:
            from src.core.helpers.placement_helpers import placed_connections

            with MediaBuyUoW(tenant_id) as connection_uow:
                booked = placed_connections(connection_uow, (media_buy_id,))
            adapters = {connection.connection_id: get_adapter(identity, connection) for connection, _ in booked}
            placements = previous
            owners_by_package = {}
        else:
            with MediaBuyUoW(tenant_id) as connection_uow:
                owners, adapters, adapter_keys, product_configs = _booking_connections(
                    connection_uow, identity, list(inputs), inputs
                )
            owners_by_package = {p.package_id: owners[p.product_id] for p in packages if p.product_id}
            plans = run_async_in_sync_context(
                plan_bookings(
                    media_buy_id,
                    request,
                    identity,
                    gate_packages,
                    owners_by_package=owners_by_package,
                    adapters=adapters,
                    adapter_types=adapter_keys,
                    product_inputs=product_configs,
                    package_pricing=package_pricing_info,
                    pacing={key: row.get("pacing") for key, row in raw_terms.items()},
                    carriers=carriers,
                    start_time="asap" if starts_asap else start_time,
                    end_time=end_time,
                    currency=approval_currency,
                )
            )
            current_hash = booking_plan_hash(plans, reviewed_assignments)
        with vendor_transaction(), MediaBuyUoW(tenant_id) as claim:
            assert claim.media_buys is not None
            claim.media_buys.lock_revision(media_buy_id)
            fresh = claim.media_buys.get_by_id_or_raise(media_buy_id)
            if fresh.status not in {
                PersistedMediaBuyStatus.PENDING_APPROVAL,
                PersistedMediaBuyStatus.PENDING_CREATIVES,
            }:
                return ApprovalResult.failed(AdCPGoneError(details=InvalidStateDetails(media_buy_id=media_buy_id)))
            if not previous:
                workflow = claim.join(WorkflowUoW).workflows
                assert workflow is not None
                review = workflow.get_booking_approval(media_buy_id, buy_principal_id, account_id=buy_account_id)
                if review is None:
                    # Historical queued buys did not record a reviewed plan. Retain the current plan for review.
                    context = workflow.create_context(principal_id=buy_principal_id)
                    review = workflow.create_step(
                        persistent_context=context,
                        step_type="booking_plan_review",
                        tool_name="create_media_buy",
                        owner="publisher",
                        status="requires_approval",
                    )
                    workflow.add_mapping(
                        step_id=review.step_id, object_id=media_buy_id, object_type="media_buy", action="create"
                    )
                if (
                    current_hash != (review.transaction_details or {}).get("booking_plan_hash")
                    or current_hash != approved_hash
                ):
                    review.transaction_details = {
                        **(review.transaction_details or {}),
                        "booking_plan_hash": current_hash,
                    }
                    review.status = "requires_approval"
                    if fresh.status != PersistedMediaBuyStatus.PENDING_APPROVAL:
                        claim.media_buys.update_status(media_buy_id, PersistedMediaBuyStatus.PENDING_APPROVAL)
                    return ApprovalResult(
                        outcome=ApprovalOutcome.REVIEW_REQUIRED, status=PersistedMediaBuyStatus.PENDING_APPROVAL
                    )
            adapter_ran = True
            creative_deadline = run_async_in_sync_context(
                _traffic_booking(
                    claim,
                    identity,
                    media_buy_id,
                    adapters,
                    None if previous else plans,
                    placements,
                    gate_packages,
                    carriers,
                    owners_by_package,
                )
            )
            resolved = resolve_flight_window_status(
                fresh,
                now=datetime.now(UTC),
                creatives_approved=True,
            )
            assert resolved is not None, (
                "flight_window() returned None for a persisted media buy; "
                "MediaBuy.start_date/end_date are NOT NULL, so this cannot happen"
            )
            written = claim.media_buys.update_status(
                media_buy_id,
                resolved,
                # Reached only after the adapter created the order, so this is the
                # commitment instant for every buy that arrives through approval.
                # The creative-review HOLD returns above this line, before the
                # adapter, and so leaves the default and stamps nothing.
                seller_committed=True,
                approved_at=approved_at,
                approved_by=approved_by,
                creative_deadline=creative_deadline,
            )
            assert written is not None, f"media buy {media_buy_id!r} vanished mid-write"
            _finish_approval_task(claim, written, identity=identity)
            logger.info(log_safe(f"[APPROVAL] Media buy {media_buy_id} -> {resolved}"))
            return ApprovalResult(
                outcome=ApprovalOutcome.EXECUTED,
                status=resolved,
                revision=written.revision,
                confirmed_at=written.confirmed_at,
            )

    except AdCPPersistedStateError as e:
        # The persisted row refused reconstruction (a NULL account_id, above); no adapter
        # ran, so this is a store defect and not an adapter failure. The buy stays
        # pending_approval so an operator who repairs the row can retry.
        logger.error(f"[APPROVAL] Persisted media buy {media_buy_id} cannot be acted on: {e}", exc_info=True)
        return ApprovalResult.failed(e)
    except Exception as e:
        import traceback

        error_traceback = traceback.format_exc()
        logger.error(f"[APPROVAL] Adapter creation failed: {e}\n{error_traceback}")
        if not adapter_ran:
            # The adapter never ran, so nothing was created and the buy has not failed —
            # it was never attempted. Persisting FAILED here would be a dead end: all
            # three approval routes gate on status == "pending_approval", so an operator
            # who fixed the underlying row could never retry.
            return ApprovalResult.failed(_approval_error(e))
        return _mark_approval_failed(tenant_id, media_buy_id, _approval_error(e), accepted=placements)


@dataclass(frozen=True)
class CreativePushFailure:
    """Why a push did not place a creative.

    ``reason`` is for the seller's log and may quote the ad server. ``error`` is what the buyer
    may read: what the ad server's failure classifies as, or None when no ad server call failed.
    """

    reason: str
    error: AdCPSalesAgentError | None = None
    failed_packages: frozenset[str] | None = None


def push_creative_to_existing_buy(
    *,
    creative_id: str,
    media_buy_id: str,
    tenant_id: str,
    package_ids: list[str] | None = None,
) -> CreativePushFailure | None:
    """Push a single approved creative to an already-active ad server line item.

    Called from approve_creative when the buy is already live but this creative
    was in pending_review at buy-approval time and was held back (#1038), and from
    sync_creatives for an approved creative assigned to a booked package (#2381).
    Local approval has already committed — failures here are non-fatal and logged.
    A creative the ad server already holds (``ad_server_creative_id`` set) is not created
    again: it is updated if its content changed since (``ad_server_creative_outdated``), and
    associated with those of the packages' line items it is not on yet.

    ``package_ids`` limits the push to those of the creative's packages on the buy;
    ``None`` pushes to every package the creative is assigned to there.

    The push acts as the buy's owner: it pushes that principal's creative, through that
    principal's assignment rows.

    Returns None on success, and the failure otherwise.
    """
    from src.core.database.repositories.uow import AdminCreativeUoW

    try:
        # TWO PHASES, SEQUENTIAL, NEVER NESTED — and the ordering is load-bearing.
        #
        # identity_of opens its own sessions (TenantContext.load, get_principal_by_id, and
        # the account read when one is named), and get_db_session() yields the
        # THREAD-SCOPED session with no nesting refcount — so its exit runs
        # session.close(); scoped.remove() on the SAME session object an enclosing unit
        # holds. Called from inside the work block, as it was, it left that unit holding a
        # closed session, and the reads and the update_data WRITE below ran against it:
        # the push returned success while the enrichment was silently never persisted
        # (GH #1644, graded by tests/integration/test_push_creative_to_existing_buy.py).
        #
        # The buy's owner is a fact of the stored buy, so phase one reads it and CLOSES,
        # phase two resolves with nothing open, and the work block opens afterwards.
        with AdminCreativeUoW(tenant_id) as buy_uow:
            assert buy_uow.media_buys is not None
            buy = buy_uow.media_buys.get_by_id(media_buy_id)
            if buy is None:
                return CreativePushFailure(f"Media buy {media_buy_id} not found")
            buy_principal_id = buy.principal_id
            buy_account_id = buy.account_id

        # Nothing is open here. This is the whole point of the split. get_adapter reads the
        # adapter config in a session of its own, so it is resolved here too.
        identity = identity_of(tenant_id, buy_principal_id, buy_account_id)

        with AdminCreativeUoW(tenant_id) as uow:
            assert uow.creatives is not None
            assert uow.assignments is not None
            assert uow.media_buys is not None

            creative = uow.creatives.get_by_id(creative_id, buy_principal_id)
            if not creative:
                return CreativePushFailure(f"Creative {creative_id} not found")
            if creative.status not in CLEARED_TO_SERVE:
                return CreativePushFailure(f"Creative {creative_id} is not approved (status={creative.status})")

            all_assignments = uow.assignments.get_by_creative(creative_id)
            matching = [
                a
                for a in all_assignments
                if a.media_buy_id == media_buy_id
                and a.principal_id == buy_principal_id
                and (package_ids is None or a.package_id in package_ids)
            ]
            if not matching:
                return CreativePushFailure(f"No assignment of creative {creative_id} to media buy {media_buy_id}")

            packages = uow.media_buys.get_packages(media_buy_id)
            from src.core.database.repositories.uow import MediaBuyUoW

            booking = uow.join(MediaBuyUoW)
            assert booking.placements is not None and booking.connections is not None
            from src.adapters import decode_connection_config, get_adapter_class

            placements = booking.placements.list_for_buy(media_buy_id)
            if not placements:
                return CreativePushFailure(f"Media buy {media_buy_id} has no recorded placement")
            requested = {assignment.package_id for assignment in matching}
            configured = booking.connections.configured_adapters()
            placements = [
                p
                for p in placements
                if requested.intersection(p.line_items)
                and (
                    identity.in_sandbox
                    or get_adapter_class(configured[p.connection_id]).capabilities.supports_creative_trafficking
                )
            ]
            if not placements:
                return None
            routed = {pid for p in placements for pid in p.line_items}
            matching = [assignment for assignment in matching if assignment.package_id in routed]

            # This creative alone is withheld when its product refuses it (a size its option
            # does not accept, say): the push is per creative, so the others are pushed.
            assert uow.products is not None
            try:
                carriers = _read_for_push(uow.products, creative, packages, matching)
            except AdCPSalesAgentError as refusal:
                return CreativePushFailure(f"Creative {creative_id} is not trafficked: {refusal}", refusal)
            revision = creative.updated_at
            adapters = {
                placed.connection_id: get_adapter(
                    identity,
                    booking.connections.get_snapshot(placed.connection_id, decode_config=decode_connection_config),
                )
                for placed in placements
            }

        failures = run_async_in_sync_context(
            deliver_booked_creatives(
                identity,
                media_buy_id,
                placements,
                adapters,
                carriers,
                expected_revisions={creative_id: revision},
                collect_failures=True,
            )
        )
        if failures:
            cause = next(iter(failures.values()))
            return CreativePushFailure(str(cause), cause, frozenset(package_id for package_id, _ in failures))
        return None

    except Exception as e:
        logger.error(
            log_safe(f"[GATE-PUSH] Unexpected error pushing creative {creative_id} to buy {media_buy_id}: {e}"),
            exc_info=True,
        )
        return CreativePushFailure(str(e), adcp_error_for(e))


#: Event-goal target kinds that aggregate conversion value, so a goal carrying one needs a
#: value-bearing event source (core/optimization-goal.json event_sources[].value_field).
_VALUE_TARGET_KINDS = frozenset({"per_ad_spend", "maximize_value"})


#: The top-level fields this seller applies. ``budget_allocation`` is applied in its fixed mode
#: only (:func:`~src.services.targeting_capabilities.refuse_unapplied_request_fields`), and a
#: ``proposal_id`` is refused with its own code. ``agency_estimate_number`` "travels with the
#: order": it is kept on the stored record, where the buy-level scenario reads it.
_APPLIED_REQUEST_FIELDS: frozenset[str] = frozenset(
    {
        "agency_estimate_number",
        "brand",
        "budget_allocation",
        "end_time",
        "name",
        "packages",
        "po_number",
        "proposal_id",
        "push_notification_config",
        "reporting_webhook",
        "start_time",
        "total_budget",
    }
)

#: Not instructions. ``governance_context`` and the deprecated ``plan_id`` are opaque governance
#: references for a governed account, which no account here is.
_NON_INSTRUCTION_REQUEST_FIELDS: frozenset[str] = frozenset(
    {
        "account",
        "adcp_major_version",
        "adcp_version",
        "context",
        "ext",
        "governance_context",
        "idempotency_key",
        "plan_id",
    }
)

#: The package fields this seller reads. ``committed_metrics``, ``measurement_terms`` and
#: ``performance_standards`` are negotiated, each answered by its own refusal when it proposes
#: what this seller cannot honor. ``optimization_goals`` is validated and not otherwise applied:
#: storyboards with no capability gate (``delivery_reporting``) require such a buy to succeed.
_APPLIED_PACKAGE_FIELDS: frozenset[str] = frozenset(
    {
        "agency_estimate_number",
        "bid_price",
        "budget",
        "catalogs",
        "committed_metrics",
        "creative_assignments",
        "creative_ids",
        "creatives",
        "format_ids",
        "format_kind",
        "format_option_refs",
        "measurement_terms",
        "optimization_goals",
        "pacing",
        "params",
        "paused",
        "performance_standards",
        "pricing_option_id",
        "product_id",
        "targeting_overlay",
    }
)
_NON_INSTRUCTION_PACKAGE_FIELDS: frozenset[str] = frozenset({"adcp_major_version", "adcp_version", "context", "ext"})

#: What this seller accepts because the pin declares it and cannot apply, DERIVED by
#: subtraction as update's are. ``media-buy/create-media-buy-request.json``: ``frequency_cap``
#: "otherwise sellers MUST reject with UNSUPPORTED_FEATURE before any mutation and MUST NOT
#: silently drop, soften, or clamp the cap"; ``daily_budget_cap`` "otherwise rejected with
#: UNSUPPORTED_FEATURE".
_UNAPPLIED_REQUEST_FIELDS: tuple[str, ...] = unapplied_fields(
    CreateMediaBuyRequest, _APPLIED_REQUEST_FIELDS, _NON_INSTRUCTION_REQUEST_FIELDS
)
_UNAPPLIED_PACKAGE_FIELDS: tuple[str, ...] = unapplied_fields(
    PackageRequest, _APPLIED_PACKAGE_FIELDS, _NON_INSTRUCTION_PACKAGE_FIELDS
)


def _refuse_package_terms_it_cannot_honor(pkg_index: int, package: PackageRequest) -> None:
    """Refuse a package asking for something this seller cannot honor, before anything is read.

    Each rule is grounded in the pinned schema (v3.2.7) and checked on the request alone.
    The catalogs rule ("sellers MUST reject requests containing multiple catalogs of the same
    type") is :func:`~src.core.validation_helpers.refuse_duplicate_catalog_types`, which create
    and update share and which runs just before this:

    - ``core/optimization-goal.json`` target_frequency: "When both min and max are present,
      max must be greater than or equal to min".
    - ``core/optimization-goal.json`` value_field: "sellers must reject these target kinds
      [per_ad_spend, maximize_value] when no event source entry includes value_field".
    - ``media-buy/package-request.json`` measurement_terms: the seller "accepts (echoed on
      confirmed package), rejects with TERMS_REJECTED, or adjusts". This seller negotiates no
      measurement terms and declares none on its products, so it can honor no proposal;
      the error names the first proposed term, as TERMS_REJECTED asks.
    """
    for goal_index, goal in enumerate(package.optimization_goals or ()):
        goal_field = package_field_path(f"optimization_goals[{goal_index}]", pkg_index)
        frequency = getattr(goal, "target_frequency", None)
        if frequency is not None and frequency.min is not None and frequency.max is not None:
            if frequency.max < frequency.min:
                raise AdCPValidationError(
                    field=f"{goal_field}.target_frequency",
                    details=ValidationDetails(package_index=pkg_index, index=goal_index),
                )
        target = getattr(goal, "target", None)
        event_sources = getattr(goal, "event_sources", None)
        if (
            event_sources is not None
            and target is not None
            and enum_value(target.kind) in _VALUE_TARGET_KINDS
            and not any(source.value_field for source in event_sources)
        ):
            raise AdCPValidationError(
                field=f"{goal_field}.event_sources",
                details=ValidationDetails(package_index=pkg_index, index=goal_index),
            )

    terms = package.measurement_terms
    proposed = None
    if terms is not None:
        proposed = next((name for name in type(terms).model_fields if getattr(terms, name) is not None), None)
    if proposed is not None:
        raise AdCPTermsRejectedError(
            details=EntityRefDetails(package_index=pkg_index),
            field=package_field_path(f"measurement_terms.{proposed}", pkg_index),
        )
    # The same negotiation: "Seller accepts, rejects with TERMS_REJECTED, or adjusts".
    if package.performance_standards:
        raise AdCPTermsRejectedError(
            details=EntityRefDetails(package_index=pkg_index),
            field=package_field_path("performance_standards", pkg_index),
        )


def _booking_pricing_info(option, bid_price) -> dict[str, Any]:
    """Record the selected contract alongside the rate fields read by legacy adapters."""
    return pricing_info_for(option, bid_price=float(bid_price) if bid_price is not None else None) | {
        "selected_option": convert_pricing_option_to_adcp(option),
    }


def _validate_pricing_model_selection(
    package: Package | PackageRequest | AdcpPackageRequest,
    product: Any,  # ProductModel from database
    campaign_currency: str | None,
    *,
    package_index: int,
) -> dict[str, Any]:
    """Validate pricing model selection for a package against product's pricing options.

    Args:
        package: Package naming a pricing_option_id, with an optional bid_price
        package_index: the package's position in the request, for the refusal's ``field``
        product: Product database model with pricing_options relationship
        campaign_currency: Optional campaign-level currency

    Returns:
        Dict with validated pricing information:
        {
            "pricing_model": str,
            "rate": float | None,
            "currency": str,
            "is_fixed": bool,
            "bid_price": float | None,
        }

    Raises:
        ToolError: If pricing_model validation fails
    """

    # Log pricing validation details at debug level
    logger.debug(
        f"[PRICING] Package {package.product_id}: pricing_option={package.pricing_option_id}, "
        f"bid_price={package.bid_price}, budget={package.budget}"
    )

    # All products must have pricing_options
    if not product.pricing_options or len(product.pricing_options) == 0:
        raise AdCPConfigurationError(details=ConfigurationDetails(product_id=product.product_id))

    # Which pricing option to use. pricing_option_id is the pin's only selector
    # (media-buy/package-request.json /required, AdCP); the legacy pricing_model
    # alias that used to be consulted as a fallback is gone with the field.
    pricing_option_id = package.pricing_option_id

    # NO UNWRAP HELPER. ``product`` is the ProductModel ORM row (see the signature), so
    # these are PricingOption ROWS -- which is what makes ``pricing_info_for`` below work
    # at all, since ``rate`` and ``is_fixed`` are columns and not fields of any union
    # member. A row has no ``root`` attribute, so the ``getattr(opt, "root", opt)`` helper
    # this replaced returned its own argument at every one of its five call sites.

    # Not specified: use the product's first pricing option
    if not pricing_option_id:
        first_option = product.pricing_options[0]
        # The option's own terms, plus the one field it cannot supply: a currency-less
        # option falls back to the campaign's, which is a property of this request.
        return _booking_pricing_info(first_option, package.bid_price) | {
            "currency": first_option.currency or campaign_currency or "USD"
        }

    # Find matching pricing option
    selected_option = None
    for option in product.pricing_options:
        # The stored id -- the same one get_products announced and the buyer sent back.
        option_id = option.pricing_option_id

        # Match by pricing_option_id, the id get_products announced
        if pricing_option_id.lower() == option_id.lower():
            selected_option = option
            break

    if not selected_option:
        # Show available options in same format as matching logic expects
        available_options = [
            f"{opt.pricing_option_id} ({opt.pricing_model} - {opt.currency})" for opt in product.pricing_options
        ]
        # The four accumulated branches used to build a sentence; each branch's VALUE is
        # what the buyer needs, so they travel as structured detail instead. The sibling
        # below (bid_price/floor_price) already relocates the same way.
        #
        # INVALID_PRICING_OPTION, the code enums/error-code.json reserves for "create_media_buy
        # when the submitted pricing option cannot be resolved", with `error.field` at the
        # offending record path (`packages[0].pricing_option_id`).
        raise AdCPInvalidPricingOptionError(
            # Reached only with a pricing_option_id in hand: an absent one returned the
            # product's first option above, so the pointer names that field unconditionally.
            field=package_field_path("pricing_option_id", package_index),
            # The three conditional spreads named one fact three ways -- which
            # requested value was not found. `rejected_value` is that fact, and
            # to_wire() drops it when unset, so the conditionals are unnecessary.
            details=PricingValidationDetails(
                product_id=product.product_id,
                available_pricing_options=available_options,
                rejected_value=pricing_option_id,
            ),
        )

    # One currency per media buy (create_media_buy.mdx, Pricing & Currency): "Every selected
    # pricing option MUST declare that currency ... Split products requiring another
    # currency into a separate media buy." The refusal is TERMS_REJECTED naming the
    # incompatible package (same document, seller-optimized allocation, which extends the
    # rule to fixed buys; graded by seller_optimized_budget.yaml
    # reject_mixed_currency_shared_buy).
    if campaign_currency and selected_option.currency != campaign_currency:
        raise AdCPTermsRejectedError(
            field=package_field_path("pricing_option_id", package_index),
            details=PricingValidationDetails(
                product_id=product.product_id,
                rejected_value=selected_option.currency,
                accepted_values=[campaign_currency],
            ),
        )

    # Validate auction pricing
    if not selected_option.is_fixed:
        if not package.bid_price:
            raise AdCPValidationError(
                field="bid_price",
                details=PricingValidationDetails(
                    product_id=product.product_id,
                    pricing_model=str(selected_option.pricing_model),
                    floor_price=(
                        str(selected_option.price_guidance.get("floor")) if selected_option.price_guidance else None
                    ),
                ),
            )

        floor_price = (
            Decimal(str(selected_option.price_guidance.get("floor", 0)))
            if selected_option.price_guidance
            else Decimal("0")
        )
        bid_decimal = Decimal(str(package.bid_price))

        if bid_decimal < floor_price:
            raise AdCPValidationError(
                details=PricingValidationDetails(
                    bid_price=str(package.bid_price),
                    floor_price=str(floor_price),
                    pricing_model=str(selected_option.pricing_model),
                ),
            )

    # Validate fixed pricing has rate
    if selected_option.is_fixed and not selected_option.rate:
        raise AdCPConfigurationError(details=ConfigurationDetails(product_id=product.product_id))

    # Validate minimum spend per package. BUDGET_TOO_LOW -- "Budget is below the seller's
    # minimum" (enums/error-code.json) -- the same code the tenant-level minimum below
    # answers with; the option's minimum is the seller's minimum for this package.
    if selected_option.min_spend_per_package and package.budget is not None:
        package_budget = Decimal(str(package.budget))
        min_spend = Decimal(str(selected_option.min_spend_per_package))
        raise_if_validation_failed(
            validate_min_package_budget(
                package_budget=package_budget,
                min_package_budget=min_spend,
                currency=selected_option.currency,
                trailer="for this pricing option",
            ),
            exc_type=AdCPBudgetTooLowError,
            requested_budget=package_budget,
            budget_limit=min_spend,
            field=package_field_path("budget", package_index),
        )

    # Return validated pricing information
    return _booking_pricing_info(selected_option, package.bid_price)


from src.core.errors.details import (
    CapabilityRefusalDetails,
    ConfigurationDetails,
    EntityRefDetails,
    ErrorProblem,
    InvalidStateDetails,
    PricingValidationDetails,
    ProductRefDetails,
    TimeWindowDetails,
    ValidationDetails,
)
from src.services.setup_checklist_service import validate_setup_complete
from src.services.slack_notifier import get_slack_notifier


def _raise_degraded_replay_outcome(
    tenant_id: str,
    idempotency_key: str,
    principal_id: str,
    *,
    account_id: str | None = None,
    req: CreateMediaBuyRequest | None = None,
) -> NoReturn:
    """Fail closed when the dup-booking backstop fired.

    Reached only when this create lost the commit race for a key another request already
    booked (the ``MediaBuy.idempotency_key`` unique index fired). Replay itself is not this
    function's job -- :func:`src.core.tools._boundary._invoke` probes the verbatim cache
    before any transport reaches this implementation, so a retry replays there. What is left
    is telling the buyer WHICH kind of loss this was. The lookup is account-scoped (the spec
    idempotency scope is agent + account + key).

    Per the spec, verbatim replay is byte-for-byte or nothing: a reconstructed body the buyer
    cannot distinguish from a faithful replay is the named failure mode, so this path never
    fabricates a response. Outcomes, in order:

    - no same-key buy: terminal ``CONFIGURATION_ERROR`` (impossible-state guard),
    - buy outlived the replay TTL: ``IDEMPOTENCY_EXPIRED`` (rule 6 fail-closed) -- the
      boundary's probe filters expired rows, so without this the buyer would silently
      re-derive a booking the seller can no longer replay,
    - canonical payload differs from the buy's stored hash: ``IDEMPOTENCY_CONFLICT``
      (rule 5). The boundary answers this for every request inside the replay window; the
      buy's ``payload_hash`` column is the DURABLE signal that outlives the cache row, so
      the answer survives eviction. Legacy rows without a stored hash carry no signal.
    - otherwise: transient ``IDEMPOTENCY_IN_FLIGHT`` with a short ``retry_after`` -- the
      winner's cache write is in flight (rule 9, reject-and-redirect); the buyer's retry with
      the SAME key replays the verbatim envelope at the boundary once it lands.
    """
    # Lazy: tests patch src.core.database.repositories.MediaBuyUoW; the call-time import binds the patched object.
    from src.core.database.repositories import MediaBuyUoW

    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None
        assert uow.idempotency_attempts is not None
        existing = uow.media_buys.find_by_idempotency_key(idempotency_key, principal_id, account_id=account_id)
        if existing is None:
            # Impossible-state guard: the race resolved, yet no buy carries the key.
            # TERMINAL is load-bearing here and the docstring above depends on it —
            # the very next outcome is a TRANSIENT IDEMPOTENCY_IN_FLIGHT for "the
            # winner's cache write is in flight, retry". Grading this one transient
            # too would collapse the two into one wire answer and invite a retry of
            # a state that cannot resolve itself. CONFIGURATION_ERROR is the pinned
            # TERMINAL code and its meaning fits: a server-side inconsistency only a
            # human at the seller can act on. INTERNAL_ERROR does NOT fit: its pinned
            # recovery is transient.
            raise AdCPConfigurationError(details=ConfigurationDetails(idempotency_key=idempotency_key))

        # Rule 6 (security.mdx#idempotency): a key the seller has seen whose
        # replay window has expired rejects rather than silently re-deriving —
        # the buyer cannot tell a faithful replay from a reconstruction this old.
        # Anchor the boundary on the cache row's STORED expires_at — the single
        # replay-window authority the probe path filters on. Fall back to the
        # MediaBuy creation time only when no cache row survives (evicted after
        # expiry, or the race winner's cache write still in flight).
        cached = uow.idempotency_attempts.find_including_expired(
            principal_id=principal_id, idempotency_key=idempotency_key, account_id=account_id
        )
        now = datetime.now(UTC)
        window_expired = (
            cached.expires_at <= now if cached is not None else now - existing.created_at > DEFAULT_REPLAY_TTL
        )
        if window_expired:
            raise AdCPIdempotencyExpiredError()

        # Rule 5, from the durable signal. Canonicalised HERE rather than passed in: this is
        # not an ``_impl``, so it may dump the request it was handed, and computing it at the
        # one site that compares it is what keeps the hash from becoming plumbing again.
        if req is not None:
            raise_on_payload_conflict(existing.payload_hash, canonical_request_hash(req))

    raise AdCPIdempotencyInFlightError(
        retry_after=1,
    )


def _submitted_approval_result(step, req: CreateMediaBuyRequest, adapters_by_product) -> CreateMediaBuyResult:
    """The submitted task envelope for a create that awaits human approval.

    Spec 3.1.1 create-media-buy-response.json: a buy awaiting a human decision is
    the CreateMediaBuySubmitted variant — status="submitted" + task_id only.
    media_buy_id/packages land on the task's completion artifact; confirmed_at/
    revision would falsely assert seller commitment (PR #1567 round-2 item 2;
    mirrors the update-path fix b8b7e751b). Single construction site shared by the
    manual-approval and config-approval branches (DRY, PR #1567 round-3).
    """
    return CreateMediaBuySubmitted(
        task_id=step.step_id,  # Client tracks approval via this ID
        errors=booked_property_list_advisories(req.packages or [], adapters_by_product),
        message=f"Media buy submitted for approval (task {step.step_id}).",
        # No explicit status: the branch's own field is a const "submitted" in the pin, and
        # stating it again here is a second place for it to be wrong.
    )


# The media_buys dup-booking backstop: a unique index over the idempotency scope
# (tenant, principal, account, key). A concurrent same-key create that loses the
# commit race violates THIS index — the signal we resolve to the winner's reply.
_IDEMPOTENCY_BACKSTOP_INDEX = "idx_media_buys_idempotency_key"


def _is_idempotency_backstop_violation(exc: IntegrityError) -> bool:
    """True iff ``exc`` is the media_buys idempotency-key unique-index collision.

    The single home for the "is this the idempotency race?" decision. The
    prefix-match-then-message-fallback mechanism is shared with every other
    constraint-narrowed recovery (``is_constraint_violation``); only the index and
    the fallback token are specific to this one. The token stays the bare column
    name rather than the index name so the fallback keeps matching drivers whose
    message names the column.
    """
    return is_constraint_violation(exc, _IDEMPOTENCY_BACKSTOP_INDEX, message_token="idempotency_key")


def _resolve_idempotency_race_or_raise(
    exc: IntegrityError,
    tenant_id: str,
    *,
    idempotency_key: str | None,
    principal_id: str,
    account_id: str | None,
    req: CreateMediaBuyRequest | None = None,
    media_buy_id: str | None = None,
) -> NoReturn:
    """Shared handler for the unique-index ``IntegrityError`` on both booking paths.

    Decides ONCE (via :func:`_is_idempotency_backstop_violation`) whether the failure is the
    idempotency-backstop collision; an unrelated integrity error re-raises unchanged. A
    backstop collision means another request won the commit for this key, so this one has no
    booking to report and :func:`_raise_degraded_replay_outcome` says which kind of loss it
    was. An orphan adapter-side order may exist.
    """
    if not _is_idempotency_backstop_violation(exc):
        raise exc
    logger.warning(
        "Idempotency race: another request won the commit for key %s%s. "
        "Failing closed; the buyer's retry replays the winner's response at the boundary. "
        "An orphan adapter-side order may exist.",
        idempotency_key,
        f" ({media_buy_id})" if media_buy_id else "",
    )
    _raise_degraded_replay_outcome(
        tenant_id,
        # Non-null whenever the backstop index fired; `or ""` only narrows the type.
        idempotency_key or "",
        principal_id,
        account_id=account_id,
        req=req,
    )


async def _create_media_buy_impl(
    req: CreateMediaBuyRequest,
    identity: AccountIdentity,
) -> CreateMediaBuyResult:
    """Create a media buy with the specified parameters.

    ``req.idempotency_key`` arrives here but this function neither probes nor caches by it:
    :func:`src.core.tools._boundary._invoke` replays a stored success and caches a fresh one
    around this call. What stays is the dup-booking backstop -- the ``media_buys`` unique
    index over (tenant, principal, account, key), whose ``IntegrityError`` only this
    function's transaction can see.

    Args:
        req: Validated CreateMediaBuyRequest with all protocol fields
        (push_notification_config is a REQUEST field, read off ``req``)
        identity: ResolvedIdentity with principal/tenant info (transport-agnostic)

    Returns:
        CreateMediaBuyResult wrapping response and status
    """
    request_start_time = time.time()
    buyer_request = req
    assignment_inputs = package_creative_inputs(req.packages or [])

    # The reporting cadence is REFUSED, not warned about, and the refusal lives where
    # product_map is in scope because the pin scopes the MUST to "all products in the media
    # buy" (search _advertised_reporting_frequencies). A warning here told the buyer
    # nothing, promised that non-daily "will be ignored", and the mechanism that would have
    # ignored it could never fire -- salesagent-8qela.171.

    # The one principal this tool holds: the row the resolver loaded, non-optional on a
    # ResolvedIdentity. Its name is read off it below; nothing here loads a principal by id.
    principal = identity.principal
    principal_id = principal.principal_id
    tenant = identity.tenant

    # SSRF gate at registration — after auth so unauthenticated callers get AUTH
    # first. Must run before workflow metadata / DB writes.
    # Use str(url): library ReportingWebhook.url is pydantic AnyUrl, not str.
    if req.reporting_webhook:
        rw_url = getattr(req.reporting_webhook, "url", None)
        reject_unsafe_webhook_registration_url(
            str(rw_url) if rw_url is not None else None,
            field="reporting_webhook.url",
        )
    if req.push_notification_config:
        registration = accept_push_notification_config(
            req.push_notification_config,
            field_prefix="push_notification_config",
        )

    # Capability refusal, above any write: the pin puts it "before any mutation". A request
    # naming a proposal is answered PROPOSAL_NOT_FOUND below, whatever else it carries.
    if req.proposal_id is None:
        refuse_ambiguous_bidding(req.packages)
        refuse_unapplied_request_fields(req, _UNAPPLIED_REQUEST_FIELDS)
        refuse_unsupported_package_members(req.packages, _UNAPPLIED_PACKAGE_FIELDS)

    # Sandbox accounts use the configured planner and simulated execution.
    # Their readiness check therefore does not require live inventory.
    validate_setup_complete(tenant.tenant_id, sandbox=identity.in_sandbox)

    # No second webhook-URL verdict here: the stored-then-fetched URLs already
    # got their correctable refusal at the registration gate above, before any
    # DB write. The egress seam's DNS-resolving verdict is deliberately NOT
    # repeated at ingest — registration must accept a public hostname whose DNS
    # has not propagated yet, and the seam re-resolves on every send anyway
    # (a resolution cached across that gap is the rebinding window it closes),
    # so the address policy is enforced where the socket is opened.

    # Context management and workflow step creation - create workflow step FIRST
    ctx_manager = get_context_manager()
    persistent_ctx = ctx_manager.create_context(tenant_id=tenant.tenant_id, principal_id=principal_id)

    # Create workflow step for tracking this operation
    # Pass model directly — ContextManager serializes at the DB boundary
    workflow_metadata: dict[str, Any] = {}
    if req.push_notification_config:
        # The VALUE's canonical dump, not the buyer's raw dict: what
        # context_manager reads back at delivery time is then gate-receipted
        # data, rehydrated through the same gate via from_stash.
        workflow_metadata["push_notification_config"] = registration.to_stash()

    step = ctx_manager.create_workflow_step(
        context_id=persistent_ctx.context_id,
        step_type="media_buy_creation",
        owner="system",
        status="in_progress",
        tool_name="create_media_buy",
        request_data=req,
        request_metadata=workflow_metadata,
    )

    # Register push notification config if provided (MCP/A2A protocol support).
    # URL was SSRF-checked above; persist via repository upsert (registration gate
    # + defense in depth).
    if req.push_notification_config:
        # Lazy: call-time import so tests that patch the UoW on the repositories package see their patched object (hoisting would bind the unpatched one at module load).
        from src.core.database.repositories import PushNotificationConfigUoW

        # No blank-URL guard here any more, and that is the TYPE doing the work
        # rather than an omission. Lane C2 needed one: _impl took a dict, the
        # registration gate is a documented no-op on blank/None URLs, so a value
        # existed for url="   " and an unguarded write persisted it. Now _impl
        # takes PushNotificationConfig, whose url is a pydantic AnyUrl —
        # PushNotificationConfig(url="   ") raises url_parsing, so a blank-url
        # config cannot be constructed, let alone arrive here. A whitespace URL
        # is refused at the wrapper, correctably, naming push_notification_config.url.
        # Log scheme+host+path only — never credentials / full auth blob.
        logger.info(
            "[MCP/A2A] Registering push notification config url=%s",
            webhook_url_for_log(registration.url),
        )
        # THE ROW IS IDENTIFIED BY ITS URL, not by anything the buyer names.
        # core/push-notification-config.json declares no ``id`` property, so a buyer
        # cannot name a row -- an earlier version dug one out of the raw wire payload,
        # which is processing a field the schema does not define.
        #
        # But identity still has to come from somewhere, or every re-registration
        # inserts and a buyer re-registering one webhook accumulates rows forever.
        # (tenant, principal, url) is the natural key and it is made of SPEC fields:
        # re-registering the same URL updates the same row, which is the behaviour
        # A2A re-registration needs, without honouring a non-spec id to get it.
        with PushNotificationConfigUoW(tenant.tenant_id) as pnc_uow:
            assert pnc_uow.push_notification_configs is not None
            _existing = pnc_uow.push_notification_configs.find_by_url(
                principal_id, str(registration.url), active_only=False
            )
            row_id = _existing.id if _existing is not None else f"pnc_{uuid.uuid4().hex[:16]}"
            _config, created = pnc_uow.push_notification_configs.upsert(
                registration,
                config_id=row_id,
                principal_id=principal_id,
            )
            logger.info(
                "[MCP/A2A] Push notification config %s: %s",
                "created" if created else "updated",
                row_id,
            )

    try:
        # Validate input parameters
        # 0. Committed-proposal execution. The DTO admits proposal_id + total_budget with no
        # packages as one of create-media-buy-request.json's three accepted shapes, and in
        # that shape "the seller derives [packages] from the committed proposal". This
        # seller issues no proposals (it never declares supports_proposals, whose default is
        # false), so no proposal_id can name one it issued: enums/error-code.json
        # PROPOSAL_NOT_FOUND is "not recognized by the seller -- ... was never issued". It
        # is answered first, on the field the buyer set, because every check below reads
        # the packages array, which this shape does not carry -- the product check used to
        # answer here with a refusal pointed at `packages`, telling the buyer to send the
        # field the shape forbids. When this seller issues proposals, this is where the
        # proposal is resolved instead.
        if req.proposal_id is not None:
            raise AdCPProposalNotFoundError(field="proposal_id", details=EntityRefDetails(proposal_id=req.proposal_id))

        # 1. Budget validation (shared validator)
        total_budget = req.get_total_budget()
        # req.get_total_budget() sums EVERY package, so no single element is at
        # fault -- the pointer names the array (salesagent-rfxfu).
        budget_err = validate_budget_positive(total_budget, field=PACKAGES_FIELD)
        if budget_err:
            raise AdCPBudgetTooLowError(field=PACKAGES_FIELD)

        # 2. DateTime validation
        now = datetime.now(UTC)

        # Validate start_time
        if req.start_time is None:
            raise AdCPValidationError(field="start_time")

        # Handle 'asap' start_time (AdCP v1.7.0).
        # No ``.root``: the DTO declares ``start_time`` as the plain union, and the pinned SDK ships
        # no ``StartTiming`` RootModel to unwrap.
        raw_start_time = req.start_time
        if raw_start_time == "asap":
            computed_start_time: datetime = now
        else:
            # Ensure start_time is timezone-aware for comparison
            # Handle case where StartTiming.root is an ISO string (the pinned SDK+)
            if isinstance(raw_start_time, str):
                computed_start_time = datetime.fromisoformat(raw_start_time)
            elif isinstance(raw_start_time, datetime):
                computed_start_time = raw_start_time
            else:
                # StartTiming that wasn't unwrapped - this shouldn't happen but handle gracefully
                raise AdCPValidationError(
                    details=ValidationDetails(received_type=type(raw_start_time).__name__),
                    field="start_time",
                )
            if computed_start_time.tzinfo is None:
                computed_start_time = computed_start_time.replace(tzinfo=UTC)

            if computed_start_time < now:
                # computed_start_time is the UNWRAPPED, tz-normalized value. Never put
                # req.start_time here: it is an adcp StartTiming RootModel, and str() of it
                # renders "root=datetime.datetime(...)" — the rendering defect the wire-safety
                # marker check grades. The unwrapped value renders as "2020-01-01 00:00:00+00:00".
                raise AdCPInvalidRequestError(
                    # BR-UC-002 grades `start_time` in details by name, so the key stays.
                    details=TimeWindowDetails(start_time=str(computed_start_time)),
                    field="start_time",
                )

        # Validate end_time
        if req.end_time is None:
            raise AdCPValidationError(field="end_time")

        # Ensure end_time is timezone-aware for comparison
        computed_end_time: datetime = req.end_time
        if computed_end_time.tzinfo is None:
            computed_end_time = computed_end_time.replace(tzinfo=UTC)

        # computed_* are the UNWRAPPED, tz-normalized values — see the start_time branch
        # above for why req.start_time must never be stringified into details.
        refuse_inverted_flight(computed_start_time, computed_end_time)

        # Assign computed times to local variables for use throughout the function
        start_time_val = computed_start_time
        end_time_val = computed_end_time

        # Update function parameters to use validated datetime objects
        # This ensures adapters receive datetime objects, not strings
        start_time = start_time_val
        end_time = end_time_val

        # 3. Package/Product validation
        product_ids = req.get_product_ids()
        logger.info(f"DEBUG: Extracted product_ids: {product_ids}")
        logger.info(
            f"DEBUG: Request packages: {[{'product_id': p.product_id, 'bid_price': p.bid_price, 'pricing_option_id': p.pricing_option_id} for p in (req.packages or [])]}"
        )
        if not product_ids:
            raise AdCPValidationError(field="packages")

        if req.packages:
            for pkg_index, package in enumerate(req.packages):
                # Check product_id field per AdCP spec
                if not package.product_id:
                    raise AdCPValidationError(field=package_field_path("product_id", pkg_index))
                refuse_duplicate_catalog_types(package.catalogs, pkg_index)
                _refuse_package_terms_it_cannot_honor(pkg_index, package)

            # Check for duplicate product_ids across packages
            product_id_counts: dict[str, int] = {}
            for package in req.packages:
                if package.product_id:
                    product_id_counts[package.product_id] = product_id_counts.get(package.product_id, 0) + 1

            duplicate_products = [pid for pid, count in product_id_counts.items() if count > 1]
            if duplicate_products:
                # No single package is at fault -- the collection is -- so the pointer names
                # the array (salesagent-rfxfu).
                raise AdCPValidationError(
                    field=PACKAGES_FIELD,
                    details=ValidationDetails(duplicate_product_ids=sorted(duplicate_products)),
                )

        # 4. Currency-specific budget validation
        # Lazy: tests patch src.core.database.repositories.MediaBuyUoW; the call-time import binds the patched object (hoisting would bind the unpatched one at module load).
        from src.core.database.repositories import MediaBuyUoW

        # Get products first to determine currency from pricing options
        with MediaBuyUoW(tenant.tenant_id) as validation_uow:
            # FIXME(#1119): raw session usages below should migrate to repository methods
            assert validation_uow.session is not None
            session = validation_uow.session
            # The products buyers are offered, through the read get_products and the catalog
            # use: a product no verified property backs is unknown here too, on the path that
            # holds the buy for review as much as on the auto-approved one (#1845).
            assert validation_uow.products is not None
            version_ids = validation_uow.products.lock_for_acceptance(product_ids)
            offers = validation_uow.list_offered(product_ids)
            products = [offer.product for offer in offers]
            # Build product lookup map
            product_map = {p.product_id: p for p in products}

            # Validate all requested product_ids exist
            missing_product_ids = set(product_ids) - set(product_map.keys())
            if missing_product_ids:
                # Gathered ACROSS every package (a set difference over all
                # product_ids), so the pointer names the array and details enumerate
                # which ids were missing (salesagent-rfxfu).
                #
                # OPERATOR-FACING, never on the wire. The typed details name what the
                # buyer asked for; only the log can say what the tenant actually offers,
                # which is the difference between "the buyer sent a bad id" and "this
                # deployment's catalog was never seeded" (a product it holds but does not
                # offer is logged by offered_products).
                logger.warning(
                    "product miss: tenant=%s requested=%s missing=%s available=%s",
                    tenant.tenant_id,
                    sorted(product_ids),
                    sorted(missing_product_ids),
                    sorted(product_map),
                )
                raise AdCPProductNotFoundError(
                    details=ProductRefDetails(missing_product_ids=sorted(missing_product_ids)),
                    field=PACKAGES_FIELD,
                )

            assert validation_uow.products is not None and validation_uow.connections is not None
            versions = {row.product_id: row for row in validation_uow.products.versions_by_id(version_ids.values())}
            inputs = {pid: version.terms for pid, version in versions.items()}
            owners, adapters_by_connection, selected_types, product_configs = _booking_connections(
                validation_uow, identity, [package.product_id for package in req.packages or ()], inputs
            )
            owner_review = validation_uow.connections.requires_review(owners.values(), "create_media_buy")
            adapters_by_product = {key: adapters_by_connection[owner] for key, owner in owners.items()}
            products_in_buy = [
                convert_product_model_to_schema(
                    offer.product,
                    selected_types[owners[offer.product.product_id]],
                    publisher_properties=offer.publisher_properties,
                )
                for offer in offers
            ]

            # The two format arms each product DECLARES, captured as the plain documents
            # the JSON columns hold, for the selector gate below. HERE because this is
            # where ``product_map`` is in scope and the rows are attached; carried out as
            # documents rather than as rows because the gate runs after this unit closes
            # and a detached row raises on attribute access.
            #
            # Read through ``format_contract``, the same contract the converted schema
            # Product is built from, so a selector is graded against exactly the arms the
            # buyer was announced -- including a linked profile's.
            declared_format_arms = {
                product_id: (list(row.format_contract.format_options or []), list(row.format_contract.format_ids))
                for product_id, row in product_map.items()
            }
            # The placements each product stores, captured beside its arms for the same
            # reason: the gate's coverage rule reads them after this unit closes. They are the
            # stored documents ``get_products`` serves unchanged, and each states its ``mode``
            # (``ck_products_placements_explicit``), so the gate grades the mode the buyer was shown.
            # Beside them, the publishers a product WITHOUT placements is sliced by.
            from src.core.format_satisfaction import coverage_publishers

            declared_inventory = {
                product_id: (list(row.placements or []), coverage_publishers(row))
                for product_id, row in product_map.items()
            }

            # AdCP spec (core/targeting.json): "Sellers SHOULD return a validation
            # error if the product has property_targeting_allowed: false."
            # Lives here because product_map is in scope; the rest of targeting
            # validation runs further down outside this UoW block.
            if req.packages:
                property_targeting_violations = [
                    v
                    for package in req.packages
                    if package.product_id in product_map
                    and (
                        v := validate_property_targeting_allowed(
                            product_map[package.product_id], package.targeting_overlay
                        )
                    )
                ]
                raise_if_property_targeting_violations(property_targeting_violations)

            # core/reporting-webhook.json makes ``reporting_frequency`` required, enumerates
            # [hourly, daily, monthly], and says of it: "Must be supported by all products in
            # the media buy." core/reporting-capabilities.json makes
            # ``available_reporting_frequencies`` required on every product, so the buyer's
            # value has to lie in the INTERSECTION of what this buy's products advertise.
            #
            # REFUSED HERE RATHER THAN IGNORED LATER. This site used to be a warning at the
            # top of the function ("Hourly and monthly reporting will be ignored until
            # implemented") that no buyer ever saw, while the scheduler's own skip could
            # never fire -- it read ``reporting_webhook["frequency"]`` and the stored
            # document carries ``reporting_frequency``, so a non-daily registration was
            # DELIVERED DAILY instead of refused or honoured (salesagent-8qela.171). A
            # refusal at registration tells the buyer at the only moment they can act, and
            # it is the shape the pin supports: the MUST above is a constraint on the
            # REGISTRATION's validity, so an unsupported value is a request fault.
            #
            # UNSUPPORTED_FEATURE, not a schema error. L3/error-handling.mdx :191 forbids
            # returning VALIDATION_ERROR with ``keyword: "enum"`` when the seller narrows a
            # public enum to its own subset -- "the public-spec replay would accept the
            # value; the seller rejects on private state" -- and names POLICY_VIOLATION or
            # UNSUPPORTED_FEATURE instead. The refusal is a capability gap, so
            # ``accepted_values`` names what this buy's products do advertise.
            if req.reporting_webhook is not None:
                requested_cadence = getattr(req.reporting_webhook, "reporting_frequency", None)
                if requested_cadence is not None:
                    advertised = _advertised_reporting_frequencies(
                        [
                            product_map[package.product_id]
                            for package in (req.packages or [])
                            if package.product_id in product_map
                        ]
                    )
                    if str(requested_cadence) not in advertised:
                        raise AdCPCapabilityNotSupportedError(
                            details=CapabilityRefusalDetails(
                                capability="reporting_frequency",
                                rejected_value=str(requested_cadence),
                                accepted_values=sorted(advertised),
                            ),
                            field="reporting_webhook.reporting_frequency",
                        )

            for index, package in enumerate(req.packages or []):
                if package.product_id in product_map:
                    _refuse_committed_metrics_beyond_product(index, package, product_map[package.product_id])

            # Resolve legacy pricing_option_id values to actual product pricing_option_ids
            # This happens when using the legacy product_ids parameter (auto-converted to packages)
            if req.packages:
                for package in req.packages:
                    if package.pricing_option_id == "legacy_conversion" and package.product_id in product_map:
                        product = product_map[package.product_id]
                        # Use the first pricing option from the product
                        if product.pricing_options and len(product.pricing_options) > 0:
                            # No unwrap: ``product_map`` holds ProductModel ORM rows, whose
                            # pricing_options are rows, and a row has no ``root``.
                            first_option = product.pricing_options[0]
                            package.pricing_option_id = first_option.pricing_option_id
                            logger.info(
                                f"Resolved legacy pricing_option_id for product {package.product_id}: {package.pricing_option_id}"
                            )

            # The buy's one currency. When the buyer sends total_budget, its currency IS the
            # denomination ("Its currency is the single media-buy denomination",
            # create_media_buy.mdx, total_budget), so every package -- the first included --
            # is checked against it below. Otherwise the first package's selected option sets it.
            request_currency: str | None = req.total_budget.currency if req.total_budget else None

            # Otherwise, the currency of the first package's selected pricing option
            if not request_currency and req.packages:
                first_package = req.packages[0]
                package_product_ids = [first_package.product_id] if first_package.product_id else []

                if package_product_ids and package_product_ids[0] in product_map:
                    product = product_map[package_product_ids[0]]
                    pricing_options = product.pricing_options or []

                    # The SELECTED pricing option supplies the currency: "Every selected
                    # pricing option MUST declare that currency" (create_media_buy.mdx,
                    # Pricing & Currency). Reading the product's first option instead let a
                    # package selecting a EUR option on a USD-first product pass the tenant
                    # and ad-server currency gates as USD. An id matching no option falls
                    # back to the first; the pricing check below refuses that id anyway.
                    if pricing_options:
                        # A PricingOption ORM row; ``currency`` is a column, and a row has
                        # no ``root`` for the deleted unwrap helper to have found.
                        requested_id = (first_package.pricing_option_id or "").lower()
                        selected = next(
                            (po for po in pricing_options if po.pricing_option_id.lower() == requested_id),
                            pricing_options[0],
                        )
                        request_currency = selected.currency

            # Fallback to deprecated/legacy sources
            # Note: currency and budget fields no longer exist on CreateMediaBuyRequest per AdCP spec
            # They have been moved to package level. Check with hasattr/getattr for backward compat.
            legacy_currency = getattr(req, "currency", None)
            legacy_budget = getattr(req, "budget", None)
            if not request_currency and legacy_currency:
                # Deprecated field, but still supported for backward compatibility
                request_currency = legacy_currency
            elif not request_currency and legacy_budget:
                # Legacy: Extract currency from Budget object (if it's an object)
                if hasattr(legacy_budget, "currency"):
                    request_currency = legacy_budget.currency
            elif not request_currency and req.packages and req.packages[0].budget:
                # Legacy: Extract currency from package budget object (if it's an object)
                if hasattr(req.packages[0].budget, "currency"):
                    request_currency = req.packages[0].budget.currency

            # Final fallback
            if not request_currency:
                request_currency = "USD"

            # Get currency limits for this tenant and currency
            currency_stmt = select(CurrencyLimit).where(
                CurrencyLimit.tenant_id == tenant.tenant_id, CurrencyLimit.currency_code == request_currency
            )
            currency_limit = session.scalars(currency_stmt).first()

            # Check if tenant supports this currency
            if not currency_limit:
                # Currency support is a seller capability, not a malformed request:
                # emit UNSUPPORTED_FEATURE (matches the update path and UC-002 ext-d).
                raise AdCPCapabilityNotSupportedError(
                    details=CapabilityRefusalDetails(capability="currency", rejected_value=request_currency),
                )

            # NEW: Validate pricing_model selections (AdCP PR #88)
            # Store validated pricing info for later use in adapter
            # Use index-based keys since package IDs aren't generated yet
            package_pricing_info_by_index = {}
            if req.packages:
                for idx, package in enumerate(req.packages):
                    # Get product ID for this package (AdCP spec: single product per package)
                    # Get product_id from package (AdCP spec has product_id field)
                    package_product_ids = [package.product_id] if package.product_id else []

                    # Validate pricing for the product
                    if package_product_ids:
                        product_id = package_product_ids[0]
                        if product_id in product_map:
                            try:
                                pricing_info = _validate_pricing_model_selection(
                                    package=package,
                                    product=product_map[product_id],
                                    campaign_currency=request_currency,
                                    package_index=idx,
                                )
                                # Store by index (package IDs aren't generated yet)
                                package_pricing_info_by_index[idx] = pricing_info
                            except AdCPSalesAgentError:
                                # Re-raise pricing validation errors as-is, preserving
                                # the typed AdCPSalesAgentError code/details/recovery hints rather
                                # than stripping to a string-only ValueError.
                                raise

            # Validate minimum product spend (legacy + new pricing_options)
            if currency_limit.min_package_budget:
                # Build map of product_id -> minimum spend
                product_min_spends = {}
                for product in products:
                    # Use product pricing_options min_spend if set, otherwise use currency limit minimum
                    min_spend = currency_limit.min_package_budget
                    if product.pricing_options and len(product.pricing_options) > 0:
                        # Find pricing option matching the request currency (not just first option)
                        matching_option = next(
                            (po for po in product.pricing_options if po.currency == request_currency), None
                        )
                        if matching_option and matching_option.min_spend_per_package is not None:
                            min_spend = matching_option.min_spend_per_package
                    if min_spend is not None:
                        product_min_spends[product.product_id] = Decimal(str(min_spend))

                # Validate budget against minimum spend requirements
                if product_min_spends:
                    # Check if we're in legacy mode (packages without budgets)
                    is_legacy_mode = req.packages and all(not pkg.budget for pkg in req.packages)

                    # For packages with budgets, validate each package's budget
                    if req.packages and not is_legacy_mode:
                        for pkg_index, package in enumerate(req.packages):
                            # Skip packages without budgets (shouldn't happen in v2.4 format)
                            if not package.budget:
                                continue

                            # Package.budget is now always float | None (per AdCP spec)
                            package_budget = Decimal(str(package.budget))

                            # Package currency is always request_currency (single currency per media buy)
                            package_currency = request_currency

                            # Get the product for this package
                            package_product_ids = [package.product_id] if package.product_id else []

                            if not package_product_ids:
                                continue

                            # Look up minimum spend for this package's currency
                            for product_id in package_product_ids:
                                if product_id not in product_map:
                                    continue

                                product = product_map[product_id]

                                # Find minimum spend for this package's currency
                                package_min_spend: Decimal | None = None

                                # First check if product has pricing option for this currency
                                if product.pricing_options:
                                    matching_option = next(
                                        (po for po in product.pricing_options if po.currency == package_currency), None
                                    )
                                    if matching_option and matching_option.min_spend_per_package is not None:
                                        package_min_spend = Decimal(str(matching_option.min_spend_per_package))

                                # If no product override, check currency limit
                                if package_min_spend is None:
                                    # Use the already-fetched currency_limit
                                    if currency_limit.min_package_budget:
                                        package_min_spend = Decimal(str(currency_limit.min_package_budget))

                                # Validate if minimum spend is set
                                if package_min_spend:
                                    raise_if_validation_failed(
                                        validate_min_package_budget(
                                            package_budget=package_budget,
                                            min_package_budget=package_min_spend,
                                            currency=package_currency,
                                            trailer="for products in this package",
                                        ),
                                        exc_type=AdCPBudgetTooLowError,
                                        requested_budget=package_budget,
                                        budget_limit=package_min_spend,
                                        field=package_field_path("budget", pkg_index),
                                    )
                    else:
                        # Legacy mode: single total_budget for all products
                        applicable_min_spends = list(product_min_spends.values())
                        if applicable_min_spends:
                            required_min_spend = max(applicable_min_spends)
                            budget_decimal = Decimal(str(total_budget))

                            raise_if_validation_failed(
                                validate_min_package_budget(
                                    package_budget=budget_decimal,
                                    min_package_budget=required_min_spend,
                                    currency=request_currency,
                                    subject="Total",
                                    trailer="for the selected products",
                                ),
                                exc_type=AdCPBudgetTooLowError,
                                requested_budget=budget_decimal,
                                budget_limit=required_min_spend,
                            )

            # Validate maximum daily spend per package (if set)
            # This is per-package to prevent buyers from splitting large budgets across many packages
            if currency_limit.max_daily_package_spend:
                flight_days = (end_time_val - start_time_val).days
                if flight_days <= 0:
                    flight_days = 1

                # Check if we're in legacy mode (packages without budgets)
                is_legacy_mode = req.packages and all(not pkg.budget for pkg in req.packages)

                # For packages with budgets, validate each package's daily budget
                if req.packages and not is_legacy_mode:
                    for package in req.packages:
                        if not package.budget:
                            continue
                        # Package.budget is now always float | None (per AdCP spec)
                        package_budget = Decimal(str(package.budget))
                        raise_if_validation_failed(
                            validate_max_daily_package_spend(
                                package_budget=package_budget,
                                flight_days=flight_days,
                                max_daily_spend=Decimal(str(currency_limit.max_daily_package_spend)),
                                currency=request_currency,
                                limit_label="maximum daily spend per package",
                                trailer="This protects against accidental large budgets.",
                            ),
                            exc_type=AdCPBudgetExceededError,
                            requested_budget=package_budget,
                            budget_limit=Decimal(str(currency_limit.max_daily_package_spend)),
                        )
                else:
                    # Legacy mode: validate total budget
                    raise_if_validation_failed(
                        validate_max_daily_package_spend(
                            package_budget=Decimal(str(total_budget)),
                            flight_days=flight_days,
                            max_daily_spend=Decimal(str(currency_limit.max_daily_package_spend)),
                            currency=request_currency,
                            subject="Daily",
                            limit_label="maximum daily spend",
                            trailer="This protects against accidental large budgets.",
                        ),
                        exc_type=AdCPBudgetExceededError,
                        requested_budget=Decimal(str(total_budget)),
                        budget_limit=Decimal(str(currency_limit.max_daily_package_spend)),
                    )

        # targeting_overlay is at package level per AdCP spec.
        refuse_invalid_package_overlays([pkg.targeting_overlay for pkg in req.packages or []])

    except (AdCPSalesAgentError, ValueError, PermissionError) as e:
        # Audit-update then re-raise via the shared helper so this early-validation
        # exit threads the two-layer envelope into workflow_step.response_data the
        # same way the post-adapter failure exits do — push-notification subscribers
        # see the same wire shape the synchronous caller receives, and the audit
        # write is try/except-wrapped so a DB hiccup can't shadow the original error.
        # Typed AdCPSalesAgentError propagates to the transport boundary which translates to
        # the spec two-layer wire envelope; ValueError/PermissionError propagate so
        # the boundary wrappers translate them to AdCPValidationError /
        # AdCPAuthorizationError with correct wire codes (the prior
        # "return CreateMediaBuyResult(VALIDATION_ERROR)" path silently mis-tagged
        # PermissionError as VALIDATION_ERROR).
        ctx_manager.audit_workflow_step_failure_if_present(step, e)
        raise

    assert step is not None
    assert persistent_ctx is not None

    # Principal already validated earlier (before context creation) to avoid foreign key errors

    try:
        # Handle incoming creatives array in packages (upload to library and get IDs)
        # This MUST happen BEFORE checking manual approval so creatives are uploaded for BOTH manual and auto flows
        logger.info(f"[INLINE_CREATIVE_DEBUG] req.packages exists: {req.packages is not None}")
        if req.packages:
            logger.info(f"[INLINE_CREATIVE_DEBUG] req.packages count: {len(req.packages)}")
            for idx, pkg in enumerate(req.packages):
                logger.info(
                    f"[INLINE_CREATIVE_DEBUG] Package {idx}: product_id={pkg.product_id}, creatives_count={len(pkg.creatives) if pkg.creatives else 0}"
                )
            try:
                logger.info("[INLINE_CREATIVE_DEBUG] Calling process_and_upload_package_creatives")
                # Cast packages to local PackageRequest type (runtime compatible, mypy list invariance)
                updated_packages, uploaded_ids = process_and_upload_package_creatives(
                    packages=cast(list[PackageRequest], req.packages),
                    identity=identity,
                    # The nested creative sync is built as a real SyncCreativesRequest, so
                    # it carries THIS request's account and context rather than a set of
                    # loose fields with no request behind them. Not the client key: it calls
                    # the creative-sync SERVICE, which does no idempotency.
                    account=req.account,
                    principal_id=principal_id,
                    tenant=tenant,
                )
                # Replace packages with updated versions (functional approach)
                req = req.model_copy(update={"packages": updated_packages})
                logger.info("[INLINE_CREATIVE_DEBUG] Updated req.packages with creative_ids")
                if uploaded_ids:
                    logger.info(f"Successfully uploaded creatives for {len(uploaded_ids)} packages: {uploaded_ids}")
            except AdCPSalesAgentError as e:
                # Update workflow step on failure (only if step exists)
                if step:
                    ctx_manager.update_workflow_step(step.step_id, status="failed", error_message=str(e))
                raise

        # --- Canonical format satisfaction, for EVERY approval mode ---------------------
        #
        # ABOVE the two approval branches, which is the whole of the fix: both of them
        # return (:3147 and :3267 before this moved), and the gate used to sit after both,
        # so a tenant with human_review_required=True was served by a seller that applied
        # no selector rule at all -- not the closed set, not the params rules, not M2, not
        # the resolution/selection split, not CONFLICTING_SELECTORS. Measured: one product
        # fixing 300x250, one package selecting a bare `image`, and the ONLY difference the
        # tenant column -- REFUSED on auto, ACCEPTED and parked on manual
        # (salesagent-gz86t).
        #
        # ONE CALL, not a second gate. ``core/product-format-declaration.json`` says
        # ``format_options[]`` is "rejected at create_media_buy REGARDLESS OF PREFERENCE"
        # and ``media-buy/package-request.json`` states its four receiver steps with no
        # approval-mode condition, so there is one question and it has one asking site.
        # The package loop below READS this record rather than re-resolving, which is work
        # item C6's rule applied to the resolution itself: recorded once, where it was
        # decided.
        #
        # THE REPO ALREADY STATED THIS INVARIANT and already honours it one line below, for
        # creatives: ``_pre_validate_package_creatives`` is "shared by the auto-approval
        # and manual-approval create paths so the same buyer input is rejected identically
        # ... REGARDLESS OF THE TENANT'S APPROVAL MODE, BEFORE any media-buy state is
        # persisted". The selector gate arrived later and did not follow suit; this is it
        # following suit.
        selector_resolutions = _resolve_package_selectors(
            req, declared_format_arms, declared_inventory, tenant.tenant_id
        )

        # Convert products to MediaPackages
        # CRITICAL: Iterate over req.packages, not products_in_buy, to handle multiple packages with same product_id
        # Example: 2 packages with same product_id but different targeting (US vs CA) must create 2 MediaPackages
        packages: list[MediaPackage] = []
        # THE PROJECTION IS RECORDED AT ACCEPT, which is work item C6: the declaration each
        # package's selector SELECTED is snapshotted here, where the selector was graded,
        # and every later reader -- the persisted ``package_config``, the response's
        # ``formats_to_provide``, and the legacy array derived from it -- reads this list
        # rather than asking the product again. ``core/package.json`` requires exactly that
        # of the field: "immutable canonical creative contracts established for this
        # package ... the live Product is never substituted for the package snapshot", and
        # core/package-format-snapshot.json adds "never mutate this snapshot in place".
        # Recomputing it two loops later would read a product row that may have been edited
        # in between, which is the substitution the pin forbids.
        #
        # Parallel to ``req.packages`` by index, like ``package_pricing_info_by_index``
        # above it. A package whose product narrows neither format arm, or that names no
        # selector, records an EMPTY tuple -- there is no canonical declaration to snapshot,
        # and ``formats_to_provide`` is ``minItems: 1`` so it is then absent rather than [].
        format_snapshots_by_index: list[tuple[LibraryPackageFormatSnapshot, ...]] = []
        assert req.packages is not None, "packages required - validated earlier"
        # 0-based for the JSON pointer; details keep the human 1-based position.
        for pkg_index, pkg in enumerate(req.packages):  # Iterate over request packages
            idx = pkg_index + 1
            # Find the product for this package (from schema catalog, not database model)
            # Package has product_id field per AdCP spec
            pkg_product_id = pkg.product_id

            if not pkg_product_id:
                raise AdCPValidationError(
                    details=ValidationDetails(package_index=idx),
                    field=package_field_path("product_id", pkg_index),
                )

            pkg_product: Product | None = None
            for p in products_in_buy:
                if p.product_id == pkg_product_id:
                    pkg_product = p
                    break

            if not pkg_product:
                # The existence check above reads the same offered products
                # (list_offered), so this is reached only when a product stops being
                # offered between that read and this one (#1845).
                raise AdCPProductNotFoundError(
                    details=ProductRefDetails(package_index=idx, product_id=pkg_product_id),
                    field=package_field_path("product_id", pkg_index),
                )

            # Determine format_ids to use
            format_ids_to_use: list[FormatId] = []
            # The declaration this package's selector selects, once it is graded. Declared
            # here so the index stays aligned with ``req.packages`` whichever branch runs.
            pkg_format_snapshots: tuple[LibraryPackageFormatSnapshot, ...] = ()

            # Use format_ids from request package if provided
            matching_package = pkg  # The package we're iterating over

            # --- The selected declaration, READ from where it was decided ---------------
            #
            # The resolution ran ONCE, above both approval branches
            # (``_resolve_package_selectors``), which is what holds every tenant to the
            # product's declarations whatever its approval mode. Re-resolving here would be
            # a second asking site free to disagree with the one that admitted the request;
            # work item C6's rule is that the projection is recorded where it was decided,
            # and that applies to the decision as much as to its output.
            #
            # A package with no entry resolved nothing to select -- the product narrows
            # neither arm, or the request named no selector -- and records an empty tuple,
            # which keeps ``formats_to_provide`` absent rather than an empty array the pin
            # does not allow (``minItems: 1``).
            pkg_format_snapshots = _package_format_snapshots(
                selector_resolutions.get(pkg_index), product_id=pkg_product.product_id
            )
            format_snapshots_by_index.append(pkg_format_snapshots)

            # If found and has format_ids, validate and use those
            if matching_package and matching_package.format_ids:
                from src.core.format_resolver import format_identity_or_none, resolved_dimensions

                # Whether the requested formats are ones the product accepts was decided
                # ONCE, by ``_resolve_package_selectors``, which refuses every lane's
                # unsatisfied route UNSUPPORTED_FEATURE before this loop runs -- the
                # deprecated lane included (media-buy/package-request.json, "Format selector
                # contract (normative)"). Nothing is left to refuse here.
                #
                # This used to be a second, independent gate: the set difference of the
                # request's raw ``(agent_url, id)`` keys against the product's
                # ``format_ids``. That is the comparison core/product-format-declaration.json
                # forbids under "Format matching vs satisfaction (normative)" -- "do not
                # exact-match raw (agent_url, id) pairs once a format_id has been projected"
                # -- and docs/creative/template-format-ids.mdx § Compatibility says the same:
                # "do all matching on the canonical shape". So it refused what satisfaction
                # had just accepted: ``display_300x250_image`` against a product whose
                # declaration and deprecated arm name ``display_300x250`` (both normalize to
                # display_image 300x250), and ANY legacy selector against a canonical-only
                # product, whose empty arm made every key "unsupported"
                # (salesagent-ol033.20.26).

                # Merge dimensions from product's format_ids if request format_ids don't have them.
                # This handles the case where buyer specifies a format but not dimensions.
                # Keyed on the federation identity, so a request naming a product entry by a
                # respelling of its agent still finds that entry's dimensions. A request
                # spelled differently from the entry it normalizes onto finds none and keeps
                # its own, which is a FALLBACK missing, never a refusal.
                product_format_dimensions: dict[FormatKey, tuple[int | None, int | None, float | None]]
                product_format_dimensions = {}
                for fmt in pkg_product.format_ids or []:
                    fmt_identity = format_identity_or_none(fmt)
                    if fmt_identity:
                        product_format_dimensions[fmt_identity] = (fmt.width, fmt.height, fmt.duration_ms)

                # Process request format_ids, merging dimensions from the product where the
                # buyer named a format without sizing it. ONE rule, asked of
                # ``format_resolver.resolved_dimensions``, which the approval path's
                # ``snapshot_adapter_format_ids`` asks the same question of with the recorded
                # snapshot's ``params`` as its fallback instead of the product's catalogue.
                # Two fallback SOURCES, one policy -- so one function, per CLAUDE.md § DRY.
                #
                # THE THREE BRANCHES THIS REPLACED EXPRESSED A TWO-WAY DECISION: "the request
                # stated its dimensions" and "neither the request nor the product stated them"
                # both constructed the request's own width, height and duration_ms, character
                # for character. Only the middle case differed.
                for req_fmt in matching_package.format_ids:
                    req_fmt_identity = format_identity_or_none(req_fmt)
                    product_dims = product_format_dimensions.get(req_fmt_identity) if req_fmt_identity else None
                    width, height, duration_ms = resolved_dimensions(
                        req_fmt, fallback=product_dims or (None, None, None)
                    )
                    format_ids_to_use.append(
                        FormatId(
                            agent_url=req_fmt.agent_url,
                            id=req_fmt.id,
                            width=width,
                            height=height,
                            duration_ms=duration_ms,
                        )
                    )

            # Fallback to product's formats if no request format_ids
            if not format_ids_to_use:
                if pkg_product.format_ids:
                    # Convert product.format_ids to FormatId objects if they're strings or dicts
                    # No tenant field declares a creative agent URL; the dict shim this
                    # replaced always answered None, so the reference agent is the one.
                    default_agent_url = "https://creative.adcontextprotocol.org"
                    for fmt_item in pkg_product.format_ids:
                        if isinstance(fmt_item, str):
                            # Convert legacy string format to FormatId object
                            format_ids_to_use.append(FormatId(agent_url=default_agent_url, id=fmt_item))
                        elif isinstance(fmt_item, dict):
                            # Convert dict to FormatId object (preserves width/height/duration_ms)
                            # Ensure agent_url is set
                            if "agent_url" not in fmt_item or not fmt_item["agent_url"]:
                                fmt_item = {**fmt_item, "agent_url": default_agent_url}
                            format_ids_to_use.append(FormatId(**fmt_item))
                        elif isinstance(fmt_item, FormatId):
                            # Already a FormatId object
                            format_ids_to_use.append(fmt_item)
                        else:
                            # Unknown type - try to cast (backward compatibility)
                            format_ids_to_use.append(cast(FormatId, fmt_item))
                else:
                    format_ids_to_use = []

            # Generate permanent package ID (not product_id)
            package_id = f"pkg_{pkg_product.product_id}_{secrets.token_hex(4)}_{idx}"

            # The package's own budget at the unit price of the option it selected
            # (validated above into package_pricing_info_by_index; a package whose product
            # does not exist was refused before this loop). A seller-optimized package may
            # omit its budget (media-buy/package-request.json), and books the buy's total.
            unit_cost, volume = package_volume(
                float(total_budget if pkg.budget is None else pkg.budget),
                package_pricing_info_by_index[pkg_index],
            )

            delivery_type_str = enum_value(pkg_product.delivery_type)

            delivery_type_value: Literal["guaranteed", "non_guaranteed"] = cast(
                Literal["guaranteed", "non_guaranteed"], delivery_type_str
            )

            packages.append(
                MediaPackage(
                    package_id=package_id,
                    name=pkg_product.name,
                    delivery_type=delivery_type_value,
                    cpm=unit_cost,
                    impressions=volume,
                    format_ids=cast(list[Any], format_ids_to_use),
                    # The selected declarations themselves, so an adapter reads the slot the
                    # seller recorded instead of re-deriving one from a deprecated name.
                    # ``None`` rather than ``[]`` for a package that selected nothing, which
                    # is the same distinction ``formats_to_provide``'s ``minItems: 1`` draws
                    # on the wire: no canonical contract recorded is not an empty one.
                    formats_to_provide=list(pkg_format_snapshots) or None,
                    targeting_overlay=(matching_package.targeting_overlay if matching_package else None),
                    product_id=pkg_product.product_id,  # Include product_id
                    budget=pkg.budget,
                    # The create-time pause the buyer asked for, on its way to the ad
                    # server. ``bool(...)`` rather than a passthrough because the
                    # generated request field is ``bool | None`` while the pin types it
                    # boolean with default false — absent and null both mean active.
                    paused=bool(matching_package.paused) if matching_package else False,
                    creative_ids=(
                        _get_creative_ids(matching_package) if matching_package else None
                    ),  # Include creative_ids from uploaded creatives
                )
            )

        # Remap package_pricing_info from index-based keys to actual package IDs
        # Note: packages loop used enumerate(products_in_buy, 1) but pricing used enumerate(req.packages) starting at 0
        remapped_package_pricing_info: dict[str, dict[str, Any]] = {}
        # Map pricing info from index to package_id
        for pkg_idx, media_pkg in enumerate(packages):
            if pkg_idx in package_pricing_info_by_index:
                # Only add to dict if package_id is not None
                if media_pkg.package_id is not None:
                    remapped_package_pricing_info[media_pkg.package_id] = package_pricing_info_by_index[pkg_idx]
            else:
                logger.warning(f"No pricing info found for package index {pkg_idx}")
        logger.debug(f"[PRICING] Mapped {len(remapped_package_pricing_info)} package pricing info")
        # Reassign to package_pricing_info for use later
        package_pricing_info = remapped_package_pricing_info

        # Create the media buy using the adapter (SYNCHRONOUS operation)
        # Defensive null check: ensure start_time and end_time are set
        if not req.start_time or not req.end_time:
            # Name WHICH one is missing. A bare raise here is indistinguishable in the log
            # from every other AdCPValidationError the create path can raise, because the
            # message is a property of the CODE (salesagent-basxl).
            raise AdCPValidationError(field="start_time" if not req.start_time else "end_time")

        # Validate all creative assignments before any adapter can place an order.
        carriers = _pre_validate_package_creatives(
            packages, tenant.tenant_id, principal_id, ctx_manager, step, tuple(version_ids.values())
        )
        assert req.packages is not None
        seller_id = f"mb_{uuid.uuid4().hex[:12]}"
        owners_by_package = {
            package.package_id: owners[term.product_id] for package, term in zip(packages, req.packages, strict=True)
        }
        plans = await plan_bookings(
            seller_id,
            AdapterCreateRequest.from_buyer_request(req),
            identity,
            packages,
            owners_by_package=owners_by_package,
            adapters=adapters_by_connection,
            adapter_types=selected_types,
            product_inputs=product_configs,
            package_pricing=package_pricing_info,
            pacing={package.package_id: term.pacing for package, term in zip(packages, req.packages, strict=True)},
            carriers=carriers,
            start_time="asap" if req.start_time == "asap" else start_time,
            end_time=end_time,
            currency=request_currency,
        )
        manual_approval_required = (
            tenant.human_review_required
            or owner_review
            or any(item.connections[owners[product_id]].review for product_id, item in inputs.items())
        )

        requested_packages = [
            _requested_package(
                term,
                snapshots,
                package_id=package.package_id,
                pricing_info=package_pricing_info[package.package_id],
                connection_id=owners[term.product_id],
                paused=package.paused,
                product_arms=declared_format_arms[term.product_id],
                booked_version_id=version_ids[term.product_id],
            )
            for term, package, snapshots in zip(req.packages, packages, format_snapshots_by_index, strict=True)
        ]
        request_packages = req.packages
        named_creative_ids = _named_creative_ids(request_packages)
        has_creatives = bool(request_packages) and all(_get_creative_ids(package) for package in request_packages)
        try:
            with MediaBuyUoW(tenant.tenant_id) as reserve:
                from src.core.database.repositories.uow import WorkflowUoW

                assert reserve.media_buys is not None and reserve.assignments is not None
                reserve.media_buys.create_from_request(
                    media_buy_id=seller_id,
                    req=buyer_request,
                    principal_id=principal_id,
                    advertiser_name=principal.name,
                    budget=total_budget,
                    currency=request_currency,
                    start_time=start_time,
                    end_time=end_time,
                    status=PersistedMediaBuyStatus.PENDING_APPROVAL
                    if manual_approval_required
                    else PersistedMediaBuyStatus.PENDING,
                    campaign_objective=getattr(req, "campaign_objective", "") or "",
                    kpi_goal=getattr(req, "kpi_goal", "") or "",
                    account_id=identity.account.account_id,
                    packages=requested_packages,
                )
                _persist_booking_assignments(
                    reserve.assignments, seller_id, principal_id, [p.package_id for p in packages], assignment_inputs
                )
                workflows = reserve.join(WorkflowUoW).workflows
                assert workflows is not None
                workflows.add_mapping(
                    step_id=step.step_id, object_id=seller_id, object_type="media_buy", action="create"
                )
                if manual_approval_required:
                    submitted = _submitted_approval_result(step, req, adapters_by_product)
                    terms = {p.package_id: assigned for p, assigned in zip(packages, assignment_inputs, strict=True)}
                    workflows.record_result(
                        step.step_id,
                        submitted,
                        status="requires_approval",
                        transaction_details={"booking_plan_hash": booking_plan_hash(plans, terms)},
                    )
        except (
            IntegrityError
        ) as exc:  # structural-guard: integrity-narrowing - the idempotency backstop re-raises unrelated failures
            return _resolve_idempotency_race_or_raise(
                exc,
                tenant.tenant_id,
                idempotency_key=req.idempotency_key,
                principal_id=principal_id,
                account_id=identity.account.account_id,
                req=req,
                media_buy_id=seller_id,
            )
        if manual_approval_required:
            get_audit_logger("AdCP", tenant.tenant_id).log_operation(
                operation="create_media_buy_pending_approval",
                principal_name=principal.name,
                principal_id=principal_id,
                adapter_id="mcp_server",
                success=True,
                details={
                    "media_buy_id": seller_id,
                    "budget": total_budget,
                    "currency": request_currency,
                    "workflow_step_id": step.step_id,
                    "context_id": persistent_ctx.context_id,
                },
            )
            try:
                notifier = get_slack_notifier(
                    {
                        "features": {
                            "slack_webhook_url": tenant.slack_webhook_url,
                            "slack_audit_webhook_url": tenant.slack_audit_webhook_url,
                        }
                    }
                )
                notifier.notify_media_buy_event(
                    event_type="approval_required",
                    media_buy_id=seller_id,
                    principal_name=principal.name,
                    details={
                        "total_budget": total_budget,
                        "po_number": req.po_number,
                        "start_time": start_time.isoformat(),
                        "end_time": end_time.isoformat(),
                        "product_ids": req.get_product_ids(),
                        "workflow_step_id": step.step_id,
                        "context_id": persistent_ctx.context_id,
                    },
                    tenant_name=tenant.name,
                    tenant_id=tenant.tenant_id,
                    success=True,
                )
            except Exception:
                logger.exception("Could not notify seller of media buy review %s", seller_id)
            return submitted

        placements: list[Placement] = []
        try:
            with vendor_transaction(), MediaBuyUoW(tenant.tenant_id) as completed:
                assert completed.media_buys is not None and completed.creatives is not None
                creative_deadline = await _traffic_booking(
                    completed,
                    identity,
                    seller_id,
                    adapters_by_connection,
                    plans,
                    placements,
                    packages,
                    carriers,
                    owners_by_package,
                )
                creatives_approved = not completed.creatives.uncleared_ids(named_creative_ids, principal_id)
                media_buy_status = _determine_media_buy_status(
                    manual_approval_required=False,
                    has_creatives=has_creatives,
                    creatives_approved=creatives_approved,
                    start_time=start_time,
                    end_time=end_time,
                    now=datetime.now(UTC),
                )
                row = completed.media_buys.confirm_initial_booking(seller_id, media_buy_status, creative_deadline)
                adcp_response = _approved_creation_response(completed, row, sandbox=identity.sandbox_echo)
                adcp_response.message = f"Media buy {seller_id} created successfully."
                adcp_response.name = req.name
                adcp_response.errors = booked_property_list_advisories(req.packages, adapters_by_product)
                workflow = completed.join(WorkflowUoW).workflows
                assert workflow is not None
                workflow.record_result(step.step_id, adcp_response)
        except Exception as cause:
            uncertain, outstanding = uncertain_placements(cause, placements)
            with MediaBuyUoW(tenant.tenant_id) as failed:
                assert failed.media_buys is not None
                if outstanding:
                    assert failed.placements is not None
                    retain_unreleased_placements(failed.placements, outstanding)
                    workflows = failed.join(WorkflowUoW).workflows
                    assert workflows is not None
                    workflows.record_unreleased_placements(step.step_id, outstanding)
                failed.media_buys.fail_initial_booking(seller_id, safe_to_retry=not uncertain)
            raise
        response_packages = adcp_response.packages

        # Log activity
        # Activity logging imported at module level

        log_tool_activity(identity, "create_media_buy", request_start_time)

        # Also log specific media buy activity
        try:
            principal_name = principal.name

            # Calculate duration using new datetime fields (resolved from 'asap' if needed)
            duration_days = (end_time_val - start_time_val).days + 1

            activity_feed.log_media_buy(
                tenant_id=tenant.tenant_id,
                principal_name=principal_name,
                media_buy_id=seller_id,
                budget=float(total_budget),
                duration_days=duration_days,
                action="created",
            )
        except Exception as e:
            # Activity feed logging is non-critical, but we should log the failure
            logger.warning(f"Failed to log media buy creation to activity feed: {e}")

        # Send Slack notification for successful media buy creation
        try:
            principal_name = principal.name

            # Build notifier config from tenant fields
            notifier_config = {
                "features": {
                    "slack_webhook_url": tenant.slack_webhook_url,
                    "slack_audit_webhook_url": tenant.slack_audit_webhook_url,
                }
            }
            slack_notifier = get_slack_notifier(notifier_config)

            # Per creatives live on each PackageRequest. Count creatives across
            # all request packages for the notification.
            notification_creatives_count = sum(len(pkg.creatives) for pkg in (req.packages or []) if pkg.creatives)
            success_details = {
                "total_budget": total_budget,
                "po_number": req.po_number,
                "start_time": start_time.isoformat(),  # Resolved from 'asap' if needed
                "end_time": end_time.isoformat(),
                "product_ids": req.get_product_ids(),
                "duration_days": (end_time_val - start_time_val).days + 1,
                "packages_count": len(response_packages) if response_packages else 0,
                "creatives_count": notification_creatives_count,
                "workflow_step_id": step.step_id,
            }

            slack_notifier.notify_media_buy_event(
                event_type="created",
                media_buy_id=seller_id,
                principal_name=principal_name,
                details=success_details,
                tenant_name=tenant.name,
                tenant_id=tenant.tenant_id,
                success=True,
            )

            logger.info(f"🎉 Sent success notification to Slack for media buy {seller_id}")
        except Exception as e:
            logger.warning(f"⚠️ Failed to send success Slack notification: {e}")

        # Log to audit logs for business activity feed
        audit_logger = get_audit_logger("AdCP", tenant.tenant_id)
        audit_logger.log_operation(
            operation="create_media_buy",
            principal_name=principal_name,
            principal_id=principal_id or "anonymous",
            adapter_id="mcp_server",
            success=True,
            details={
                "media_buy_id": seller_id,
                "total_budget": total_budget,
                "po_number": req.po_number,
                "duration_days": (end_time_val - start_time_val).days + 1,  # Resolved from 'asap' if needed
                "product_count": len(req.get_product_ids()),
                "packages_count": len(response_packages) if response_packages else 0,
            },
        )

        return adcp_response

    except AdCPSalesAgentError as adcp_err:
        # Re-raise transport-agnostic errors (CREATIVE_UPLOAD_FAILED, etc.) without wrapping.
        # audit_workflow_step_failure_if_present threads the two-layer envelope into
        # response_data so push notification subscribers see the same wire shape
        # the synchronous caller receives, AND wraps in try/except so a DB hiccup
        # during audit can't shadow the original AdCPSalesAgentError on re-raise.
        ctx_manager.audit_workflow_step_failure_if_present(step, adcp_err)
        raise

    except Exception as e:
        # Untyped exception — same workflow audit treatment, plus Slack
        # notification + adapter audit log below before re-raising.
        ctx_manager.audit_workflow_step_failure_if_present(step, e)

        # Send Slack notification for failed media buy creation
        try:
            # Get principal name for notification
            principal_name = "Unknown"
            if principal:
                principal_name = principal.name

            # Build notifier config from tenant fields
            notifier_config = {
                "features": {
                    "slack_webhook_url": tenant.slack_webhook_url,
                    "slack_audit_webhook_url": tenant.slack_audit_webhook_url,
                }
            }
            slack_notifier = get_slack_notifier(notifier_config)

            # Create failure notification details
            failure_details = {
                "total_budget": total_budget if "total_budget" in locals() else 0,
                "po_number": req.po_number,
                "start_time": (
                    start_time.isoformat() if "start_time" in locals() else None
                ),  # Resolved from 'asap' if needed
                "end_time": end_time.isoformat() if "end_time" in locals() else None,
                "product_ids": req.get_product_ids(),
                "error_message": str(e),
                "workflow_step_id": step.step_id if step else "unknown",
            }

            slack_notifier.notify_media_buy_event(
                event_type="failed",
                media_buy_id=None,
                principal_name=principal_name,
                details=failure_details,
                tenant_name=tenant.name,
                tenant_id=tenant.tenant_id,
                success=False,
                error_message=str(e),
            )

            logger.error(f"❌ Sent failure notification to Slack: {str(e)}")
        except Exception as notify_error:
            logger.warning(f"⚠️ Failed to send failure Slack notification: {notify_error}")

        # Log to audit logs for failed operation
        try:
            audit_logger = get_audit_logger("AdCP", tenant.tenant_id)
            audit_logger.log_operation(
                operation="create_media_buy",
                principal_name=principal.name if principal else "unknown",
                principal_id=principal_id or "anonymous",
                adapter_id="mcp_server",
                success=False,
                error=str(e),
                details={
                    "error_type": type(e).__name__,
                    "error_message": str(e),
                    "po_number": req.po_number if req else None,
                    "total_budget": total_budget if "total_budget" in locals() else 0,
                },
            )
        except Exception as audit_error:
            # Audit logging failure is non-critical, but we should log it
            logger.warning(f"Failed to log failed media buy creation to audit: {audit_error}")

        raise AdCPAdapterError()


# Unified update tools
