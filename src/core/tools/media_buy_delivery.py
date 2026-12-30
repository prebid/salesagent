"""Get Media Buy Delivery tool implementation.

Handles delivery metrics reporting including:
- Campaign delivery totals (impressions, spend)
- Package-level delivery breakdown
- Status filtering (active, paused, completed)
- Date range reporting
- Testing mode simulation
"""

import logging
from datetime import UTC, date, datetime, timedelta
from math import floor
from typing import Any, cast

from pydantic import RootModel
from rich.console import Console

from src.core.errors.codes import AppErrorCode, ErrorCode
from src.core.errors.details import ConfigurationDetails, EntityRefDetails
from src.core.exceptions import (
    AdCPInternalError,
    AdCPPersistedStateError,
    AdCPSalesAgentError,
    AdCPValidationError,
)
from src.core.helpers import enum_value
from src.core.validation_helpers import campaign_interval_violated
from src.core.webhooks.registration import REPORTING_STREAM_ID_FIELD, suppressed_reporting_stream


def _validate_attribution_window(attribution_window: "AttributionWindow | None") -> None:
    """Enforce BR-RULE-092 INV-5: a 'campaign'-unit Duration must have interval == 1.

    The AdCP Duration schema documents "interval must be 1 when unit is campaign"
    (the window spans the full campaign flight) in its description only — it is a
    cross-field constraint JSON Schema cannot express, so neither the SDK model nor
    FastAPI's request validation rejects ``interval != 1``. Enforce it here so a
    malformed campaign window is rejected with ``VALIDATION_ERROR`` — the canonical
    code for a business-rule violation on a well-formed payload (interval and unit
    are individually valid; only their relationship is not), per the AdCP graded
    error-compliance storyboard. The AdCP schema defines unit/model as plain enums
    with no per-field error-code, so this aligns with the other value/enum
    validations (UC-006/UC-018) rather than the earlier INVALID_REQUEST mis-pin.
    """
    if attribution_window is None:
        return
    if any(campaign_interval_violated(w) for w in (attribution_window.post_click, attribution_window.post_view)):
        raise AdCPValidationError(
            field="attribution_window",
        )


logger = logging.getLogger(__name__)
console = Console()

from adcp.types import Duration, MediaBuyStatus
from adcp.types.domains.core.attribution_window import (
    AttributionWindow as ResponseAttributionWindow,  # TODO: no stable alias in adcp.types
)
from adcp.types.domains.core.duration import (
    Unit as DurationUnit,  # TODO: no stable alias in adcp.types — Unit from adcp.types is DimensionUnit
)
from adcp.types.domains.enums.attribution_model import AttributionModel  # TODO: no stable alias in adcp.types
from adcp.types.domains.media_buy.get_media_buy_delivery_request import (
    AttributionWindow,
)

from src.core.schemas import Error, unreached_buy_advisories

# Seller platform default attribution model (BR-RULE-092). The AdCP response
# AttributionWindow requires a non-null ``model``; when the buyer does not
# specify one — or the request is honored without an explicit model — the
# seller echoes its platform default. ``last_touch`` is the documented
# platform default (industry-standard single-touch attribution).
PLATFORM_DEFAULT_ATTRIBUTION_MODEL = AttributionModel.last_touch

# the pinned SDK: Use schemas.ReportingPeriod (extends creative ReportingPeriod) for adapter compat.
# The media-buy-specific ReportingPeriod has identical fields (start, end) but different identity.
# Adapters are typed to accept schemas.ReportingPeriod, so we use that here.

from src.core.adapter_factory import Adapter, BuyAdapters
from src.core.database.models import MediaBuy
from src.core.database.repositories import MediaBuyRepository, MediaBuyUoW
from src.core.database.repositories.delivery import POLL_SEQUENCE_TASK_TYPE, DeliveryRepository
from src.core.database.repositories.uow import AuditUoW, DeliveryUoW
from src.core.resolved_identity import ResolvedIdentity, identity_of
from src.core.schemas import (
    AggregatedTotals,
    DeliveryTotals,
    DeviceTypeBreakdown,
    GeoBreakdown,
    GetMediaBuyDeliveryRequest,
    GetMediaBuyDeliveryResponse,
    MediaBuyDeliveryData,
    MediaBuyDeliveryStatus,
    PackageDelivery,
    PlacementBreakdown,
    PricingModel,
)
from src.core.schemas import (
    ReportingPeriod as MediaBuyReportingPeriod,
)
from src.core.tools._media_buy_status import (
    CANONICAL_STATUSES,
    NO_MORE_DATA_STATUSES,
    resolve_canonical_status,
)


def _is_circuit_breaker_open(tenant_id: str) -> bool:
    """Check if any circuit breaker is OPEN for the given tenant.

    Delegates to WebhookDeliveryService.has_open_circuit_breaker() public API.
    """
    from src.services.webhook_delivery_service import webhook_delivery_service

    return webhook_delivery_service.has_open_circuit_breaker(tenant_id)


def _get_media_buy_delivery_impl(
    req: GetMediaBuyDeliveryRequest, identity: ResolvedIdentity
) -> GetMediaBuyDeliveryResponse:
    """Establish who is asking, then delegate to :func:`get_media_buy_delivery`.

    A controller (critical pattern #5): it resolves the caller and validates what only a
    BUYER request can get wrong, and asks nothing about how delivery is gathered.
    """
    # BR-RULE-092 INV-5: reject a campaign-unit attribution window with interval != 1
    # (cross-field constraint the schema can't express, so it reaches us as valid).
    _validate_attribution_window(req.attribution_window)

    response = get_media_buy_delivery(req, identity=identity, webhook_context=False)
    with DeliveryUoW(identity.tenant_id) as uow:
        assert uow.deliveries is not None
        stamp_poll_sequence(response, uow.deliveries, identity.principal_id)
    return response


def stamp_poll_sequence(
    response: GetMediaBuyDeliveryResponse, deliveries: DeliveryRepository, principal_id: str
) -> None:
    """Number *response* in its buy's delivery sequence, and record that number: the one writer of the sequence.

    For the callers that report delivery to the buyer, the buyer's poll and the scheduled
    report, each once per answer. The read itself (:func:`get_media_buy_delivery`) writes
    nothing to the delivery sequence, so an operator reading a buy's delivery leaves the
    buyer's sequence as it was. It does write one audit record per failed adapter read
    (:func:`_audit_delivery_failures`).
    The sequence is the first reported buy's (persistent auto-increment per media buy via
    WebhookDeliveryLog); an answer that reports no buy is not numbered.

    The recorded row is a COUNTER, not a delivery -- nothing was sent and there is no
    destination -- so it goes through the method that says so. Does not commit: the caller's
    unit does.
    """
    if not response.media_buy_deliveries:
        return
    first_mb_id = response.media_buy_deliveries[0].media_buy_id
    response.sequence_number = deliveries.get_max_sequence_number(first_mb_id, task_type=POLL_SEQUENCE_TASK_TYPE) + 1
    deliveries.record_poll_sequence(
        principal_id=principal_id,
        media_buy_id=first_mb_id,
        sequence_number=response.sequence_number,
        notification_type=enum_value(response.notification_type),
    )


def delivery_for_media_buy(
    tenant_id: str,
    media_buy_id: str,
    *,
    start_date: str,
    end_date: str,
) -> GetMediaBuyDeliveryResponse | None:
    """Delivery for ONE media buy over one window, for a SERVER-initiated read: webhook context.

    The entry point for callers with no buyer and no request envelope: the delivery webhook
    scheduler and the operations page. They ask a domain question and this answers it;
    they neither build a buyer request nor re-enter through ``_get_media_buy_delivery_impl``,
    which would re-run an auth check that no server-initiated read can pass and skip every
    obligation the boundary performs for the calls that do.

    Statuses are active + completed, so an ended campaign still reports. ``pending_start`` is
    excluded -- a future-dated buy has no delivery to report. The caller names a buy that
    exists, so a buy whose status the read does not report is answered ``None``, nothing to
    report, decided by the rule a buyer's read applies (:func:`_get_target_media_buys`); the
    read's MEDIA_BUY_NOT_FOUND advisory is for ids a buyer supplied.

    Raises:
        As :func:`~src.core.resolved_identity.identity_of` when the buy's owner does not
        resolve, and as :func:`get_media_buy_delivery`.
    """
    req = GetMediaBuyDeliveryRequest(
        media_buy_ids=[media_buy_id],
        status_filter=[MediaBuyStatus.active, MediaBuyStatus.completed],
        start_date=start_date,
        end_date=end_date,
    )
    # Resolution from stored ids: the read acts as the buy's owner, on the buy's account.
    identity = identity_of(tenant_id, media_buy_id)
    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None
        if not _get_target_media_buys(req, identity, uow.media_buys, datetime.now(UTC).date()):
            return None
    return get_media_buy_delivery(req, identity=identity, webhook_context=True)


def _reporting_window(req: GetMediaBuyDeliveryRequest) -> tuple[datetime, datetime]:
    """The (start, end) *req* reports over: its dates, or the last 30 days when it names none.

    The window bounds the metrics only. A buy's status is its current one, evaluated at today
    (get_media_buy_delivery.mdx, 3.2.7: ``status`` is the "Current status"), so an exclusive end that
    reaches into tomorrow does not make a buy starting tomorrow active.

    Raises:
        AdCPValidationError: The start is not before the end.
    """
    if req.start_date and req.end_date:
        # Use provided date range (make timezone-aware for AwareDatetime)
        start_dt = datetime.strptime(req.start_date, "%Y-%m-%d").replace(tzinfo=UTC)
        end_dt = datetime.strptime(req.end_date, "%Y-%m-%d").replace(tzinfo=UTC)
        if start_dt >= end_dt:
            raise AdCPValidationError(field="start_date")
        return start_dt, end_dt
    # Default to last 30 days
    end_dt = datetime.now(UTC)
    return end_dt - timedelta(days=30), end_dt


def get_media_buy_delivery(
    req: GetMediaBuyDeliveryRequest, *, identity: ResolvedIdentity, webhook_context: bool
) -> GetMediaBuyDeliveryResponse:
    """Gather delivery for the buys *req* names, for an already-resolved caller.

    The service half of :func:`_get_media_buy_delivery_impl`. It asks nothing about
    transports, auth or idempotency, so a server-initiated read can reach it through
    :func:`delivery_for_media_buy` without the front door. It numbers nothing in the buyer's
    delivery sequence: a caller that reports the answer to the buyer does, through
    :func:`stamp_poll_sequence`.

    *webhook_context* says which answer the caller gets for a buy whose adapter reports
    the period unfinished (``expected_availability`` set). In webhook context the buy is
    ``reporting_delayed`` with that ``expected_availability`` (get_media_buy_delivery.mdx:
    "In webhook context, may also be `reporting_delayed`"; the response schema's
    ``expected_availability`` is "only present when status is reporting_delayed"). A
    buyer's pull gets the figures reported so far with the buy's lifecycle status (the same
    page: the seller "returns the buy in `media_buy_deliveries` with zero or partial
    metrics"). Required, so no caller gets the webhook answer by omission.
    """
    principal_id = identity.principal.principal_id
    tenant = identity.tenant

    start_dt, end_dt = _reporting_window(req)
    reporting_period = MediaBuyReportingPeriod(start=start_dt, end=end_dt)

    # One instant for the whole read: every buy's status is its current one, and the adapter
    # reports up to now. The window bounds the metrics only (:func:`_reporting_window`).
    now = datetime.now(UTC)

    # Determine which media buys to fetch from database
    # UoW scope encompasses all code that accesses MediaBuy ORM objects to prevent
    # DetachedInstanceError — the session must stay open while we read attributes
    # like buy.start_date and the package rows' package_config.
    # The buys whose adapter read failed, with the failure: audited once this unit has closed.
    delivery_failures: list[tuple[str, Exception]] = []
    with MediaBuyUoW(tenant.tenant_id) as uow:
        assert uow.media_buys is not None
        repo = uow.media_buys

        target_media_buys = _get_target_media_buys(req, identity, repo, now.date())
        # Diff requested IDs vs found IDs to report missing ones
        not_found_errors: list[Error] = []
        # Per-buy adapter failures degrade (UC-004): record an advisory error and continue
        # with the other buys instead of aborting the whole multi-buy request.
        adapter_errors: list[Error] = []
        # The buys grouped by their ad-server connection, each group with its adapter, read on this
        # unit's session. A buy the seller can no longer reach is reported below with zero
        # metrics, and in errors[] with the advisory for seller-owned stored state at its row.
        stored = BuyAdapters(identity, uow).of([buy for _, buy in target_media_buys])
        # THE BUYER'S HALF OF THE SUPPRESSED REPORTING STREAM. AdCP.1
        # ``L3/webhooks.mdx`` :666 asks for two things of a ``reporting_webhook``
        # registered without a correlation id — "Flag the missing value for the buyer
        # and suppress scheduled sends" — and :667 names THIS read as where the buyer
        # goes meanwhile: "Existing buyers need to update their registration with an ID
        # before reports resume. They can use get_media_buy_delivery while arranging
        # support."
        #
        # The suppression is the scheduler's (``delivery_webhook_scheduler``), which
        # runs in a background batch with no request to answer; the flag has to ride a
        # response, and this is the response the spec sends the buyer to. An advisory,
        # not a raised failure: the delivery data IS the answer the buyer asked for, so
        # by the advisory rule (error-architecture.md § Which lane a failure takes) the
        # response stays a success and ``errors[]`` reports what is degraded.
        #
        # It is NOT flagged at ``create_media_buy`` instead, and the reason is the
        # route's own shape: ``core/reporting-webhook.json`` does not define
        # ``operation_id`` at the 3.2 pin, so a registration omitting it is a document
        # the published schema accepts, and :666 governs buyers who ALREADY registered
        # one — for whom no create-time response exists any more.
        #
        # Flagged for every target buy before the per-buy loop, so a buy whose adapter read
        # fails, or that the seller can no longer reach, still reports its suppressed stream:
        # the advisories are independent facts.
        suppressed_stream_errors: list[Error] = [
            Error.of(  # structural-guard: advisory per-buy result in GetMediaBuyDeliveryResponse.errors[]
                ErrorCode.INVALID_REQUEST,
                field=REPORTING_STREAM_ID_FIELD,
                details=EntityRefDetails(media_buy_id=media_buy_id),
            )
            for media_buy_id, buy in target_media_buys
            if suppressed_reporting_stream(buy.raw_request)
        ]
        found_ids = {buy_id for buy_id, _ in target_media_buys}
        if req.media_buy_ids:
            for requested_id in req.media_buy_ids:
                if requested_id not in found_ids:
                    not_found_errors.append(
                        Error.of(  # structural-guard: advisory per-buy result in GetMediaBuyDeliveryResponse.errors[]
                            ErrorCode.MEDIA_BUY_NOT_FOUND,
                            details=EntityRefDetails(media_buy_id=requested_id),
                        )
                    )

        # Per-request invariant, hoisted out of the per-buy loop: the circuit breaker is
        # tenant-scoped, so one check covers every buy. The packages loaded with the buys.
        reporting_circuit_open = _is_circuit_breaker_open(tenant.tenant_id)

        # Collect delivery data for each media buy
        deliveries = []
        total_spend = 0.0
        total_impressions = 0
        media_buy_count = 0
        # Spec-optional ("if applicable") — stay None (omitted) unless at least
        # one buy reports the metric; never zeroed.
        total_clicks: float | None = None
        total_conversions: float | None = None
        total_conversion_value: float | None = None

        # Each buy reads through its group's adapter, in request order; a buy no adapter reaches
        # has none. CEILING(#2483, #2890): one group per buy, as StoredBuys.one() enforces for a
        # single buy; a buy across two keys would keep its last group here until #2483 books it
        # across them.
        adapter_of: dict[str, Adapter] = {
            media_buy_id: group.adapter for group in stored.groups for media_buy_id in group.media_buy_ids
        }
        for media_buy_id, buy, adapter in (
            (media_buy_id, buy, adapter_of.get(media_buy_id)) for media_buy_id, buy in target_media_buys
        ):
            try:
                # Determine status from the persisted lifecycle column,
                # date-refined only for serving states — the same single
                # source of truth (resolve_canonical_status) as the
                # status_filter path and get_media_buys. A canceled, rejected,
                # or draft buy inside its flight window must not report "active"
                # just because the dates line up.
                status = resolve_canonical_status(buy, now.date())

                # Override status when circuit breaker is open (reporting
                # degraded). "reporting_delayed" means "delivery data temporarily
                # unavailable, will report later", so it may only overwrite a buy
                # that is actively serving and therefore genuinely awaiting fresh
                # data. A terminal/paused buy has no more data coming, and a
                # pending buy (pending_creatives / pending_start) has never served
                # — marking either "reporting_delayed" would promise a report that
                # will never come and contradict the status_filter that selected it.
                if status == "active" and reporting_circuit_open:
                    status = "reporting_delayed"

                # Get delivery metrics from adapter
                adapter_package_metrics = {}  # Map package_id -> {impressions, spend, clicks}
                adapter_ext: dict[str, Any] = {}  # Ext data from adapter response
                total_spend_from_adapter = 0.0
                total_impressions_from_adapter = 0
                # The ad server's totals for the buy; none for a buy no adapter reaches.
                ad_server_totals: DeliveryTotals | None = None
                expected_availability: datetime | None = None

                if adapter is None:
                    # A buy no adapter reaches (its products are gone until #2483) has no figures
                    # to report. It is still reported, with zero metrics and the advisory above:
                    # pinned AdCP get_media_buy_delivery.mdx:19 (3.2.7) "the seller returns the
                    # buy in media_buy_deliveries with zero or partial metrics; the seller does
                    # not omit it".
                    spend, impressions = 0.0, 0
                else:
                    # Call adapter to get per-package delivery metrics
                    # Note: Mock adapter returns simulated data, GAM adapter returns real data from Reporting API
                    try:
                        adapter_response = adapter.get_media_buy_delivery(
                            media_buy_id=media_buy_id,
                            date_range=reporting_period,
                            today=now,
                        )

                        # Map adapter's by_package to package_id -> metrics
                        for adapter_pkg in adapter_response.by_package:
                            adapter_package_metrics[adapter_pkg.package_id] = {
                                "impressions": float(adapter_pkg.impressions),
                                "spend": float(adapter_pkg.spend),
                                "clicks": None,  # AdapterPackageDelivery doesn't have clicks yet
                                "by_placement": adapter_pkg.by_placement,
                                "by_geo": adapter_pkg.by_geo,
                                "by_device_type": adapter_pkg.by_device_type,
                            }
                            total_spend_from_adapter += float(adapter_pkg.spend)
                            total_impressions_from_adapter += int(adapter_pkg.impressions)

                        # media-buy-delivery-webhook-result.json makes both required on
                        # `totals`, but the SDK types them optional, so a None here is a
                        # non-conformant adapter response rather than a value to coerce.
                        # `or 0` would silently report zero delivery for one.
                        ad_server_totals = adapter_response.totals
                        if ad_server_totals.spend is None or ad_server_totals.impressions is None:
                            raise AdCPInternalError(details=EntityRefDetails(media_buy_id=media_buy_id))
                        spend = float(ad_server_totals.spend)
                        impressions = int(ad_server_totals.impressions)

                        # The ad server has not finished reporting the period. Any buy, not only an
                        # active one: a buy that completed yesterday still has figures to come.
                        if webhook_context and adapter_response.expected_availability is not None:
                            status = "reporting_delayed"
                            expected_availability = adapter_response.expected_availability

                    except Exception as e:
                        logger.error("Error getting delivery for %s: %s", media_buy_id, e)
                        delivery_failures.append((media_buy_id, e))
                        adapter_errors.append(
                            Error.of(  # structural-guard: advisory per-buy result in GetMediaBuyDeliveryResponse.errors[]
                                ErrorCode.SERVICE_UNAVAILABLE,
                                details=EntityRefDetails(media_buy_id=media_buy_id),
                            )
                        )
                        continue

                # One entry per persisted package: the rows are the buy's packages, under the
                # ids create_media_buy returned, each priced from the terms stored with it.
                package_deliveries = []
                for media_pkg in buy.packages:
                    package_id = media_pkg.package_id
                    pricing = _package_pricing(package_id, media_pkg.package_config.get("pricing_info"))

                    raw_placements: list[dict[str, Any]] | None = None
                    raw_geo: list[dict[str, Any]] | None = None
                    raw_device_type: list[dict[str, Any]] | None = None
                    pkg_metrics = adapter_package_metrics.get(package_id)
                    if pkg_metrics is not None:
                        package_spend = pkg_metrics["spend"]
                        package_impressions = pkg_metrics["impressions"]
                        _raw = pkg_metrics.get("by_placement")
                        raw_placements = _raw if isinstance(_raw, list) else None
                        _raw_geo = pkg_metrics.get("by_geo")
                        raw_geo = _raw_geo if isinstance(_raw_geo, list) else None
                        _raw_dt = pkg_metrics.get("by_device_type")
                        raw_device_type = _raw_dt if isinstance(_raw_dt, list) else None
                    else:
                        # Fallback: divide equally if adapter didn't return this package
                        package_spend = spend / len(buy.packages)
                        package_impressions = impressions / len(buy.packages)

                    package_clicks = (
                        # A float quotient can land just under a whole click (0.3 / 0.1), so round before flooring.
                        floor(round(package_spend / pricing["rate"], 6))
                        if pricing["pricing_model"] == PricingModel.cpc.value and pricing["rate"]
                        else None
                    )

                    # Build placement breakdown if reporting_dimensions includes "placement"
                    placement_dim = req.reporting_dimensions.placement if req.reporting_dimensions else None
                    placement_breakdown, placement_truncated = _build_placement_breakdown(
                        placement_dim, raw_placements, package_impressions, package_spend, package_clicks
                    )

                    geo_breakdown, geo_truncated = _build_geo_breakdown(
                        req, package_impressions, package_spend, raw_geo
                    )
                    device_type_breakdown, device_type_truncated = _build_device_type_breakdown(
                        req, package_impressions, package_spend, raw_device_type
                    )

                    package_deliveries.append(
                        PackageDelivery(
                            package_id=package_id,
                            impressions=package_impressions or 0.0,
                            spend=package_spend or 0.0,
                            clicks=package_clicks,
                            completed_views=None,  # Optional field, not calculated in this implementation
                            pacing_index=1.0 if status == "active" else 0.0,
                            **pricing,
                            by_placement=placement_breakdown,
                            by_placement_truncated=placement_truncated,
                            by_geo=geo_breakdown,
                            by_geo_truncated=geo_truncated,
                            by_device_type=device_type_breakdown,
                            by_device_type_truncated=device_type_truncated,
                        )
                    )

                row_totals = _row_totals(spend, impressions, ad_server_totals)

                # Validate the resolver's string against the library enum at the
                # construction site (instead of casting a lie past mypy): a status
                # outside MediaBuyDeliveryStatus fails here, at the source, rather
                # than surfacing as an opaque validation error downstream.
                status_typed = MediaBuyDeliveryStatus(status)
                delivery_data = MediaBuyDeliveryData(
                    media_buy_id=media_buy_id,
                    # The row's denomination is the stored buy's: get-media-buy-delivery-response.json
                    # (3.2.7) /properties/media_buy_deliveries/items/properties/currency, "For
                    # AdCP-authored buys it MUST equal the media-buy currency".
                    currency=buy.currency,
                    status=status_typed,
                    pricing_model=PricingModel(
                        "cpm"
                    ),  # TODO: @yusuf - remove this from adcp protocol. MediaBuy itself doesn't have pricing model. It is in package level
                    totals=row_totals,
                    by_package=package_deliveries,
                    daily_breakdown=None,  # Optional field, not calculated in this implementation
                    expected_availability=expected_availability,
                )

                deliveries.append(delivery_data)
                total_spend += spend
                total_impressions += impressions
                media_buy_count += 1
                if row_totals.clicks is not None:
                    total_clicks = (total_clicks or 0.0) + row_totals.clicks
                if row_totals.conversions is not None:
                    total_conversions = (total_conversions or 0.0) + row_totals.conversions
                if row_totals.conversion_value is not None:
                    total_conversion_value = (total_conversion_value or 0.0) + row_totals.conversion_value

            except AdCPSalesAgentError:
                # A typed AdCPSalesAgentError from per-buy processing propagates to the boundary
                # translator for a spec-compliant envelope.
                raise
            except Exception as e:
                # Surface the per-buy failure as an advisory (mirrors the adapter
                # handler above) so the buy does not silently vanish from the
                # response — the caller sees an errors[] entry, not a shorter list.
                logger.error("Error processing delivery for %s: %s", media_buy_id, e)
                adapter_errors.append(
                    Error.of(  # structural-guard: advisory per-buy result in GetMediaBuyDeliveryResponse.errors[]
                        # INTERNAL_ERROR, not SERVICE_UNAVAILABLE. This branch said the
                        # latter because "the ADAPTER was unreachable ... matches the
                        # sibling adapter handler above" -- but the adapter cannot reach
                        # here. Its call at :313 sits in its OWN try whose handler
                        # (:343) catches Exception and `continue`s, so an adapter
                        # failure is advised there and never arrives at this outer branch.
                        # What does arrive is a crash in OUR per-buy processing, which
                        # is not a downstream outage and which retrying cannot fix.
                        # The reasoning was copied from the sibling along with the code
                        # (salesagent-tay20).
                        #
                        # WHICH buy failed still travels in details, not in the
                        # sentence: message is derived from the code.
                        AppErrorCode.INTERNAL_ERROR,
                        details=EntityRefDetails(media_buy_id=media_buy_id),
                    )
                )
                # Skip this media buy and continue with others

        # Each buy no adapter reaches, at its row in media_buy_deliveries.
        reported = [delivery.media_buy_id for delivery in deliveries]
        adapter_errors.extend(
            unreached_buy_advisories(
                (
                    unreached.media_buy_id,
                    f"media_buy_deliveries[{reported.index(unreached.media_buy_id)}]"
                    if unreached.media_buy_id in reported
                    else "media_buy_deliveries",
                )
                for unreached in stored.unreached
            )
        )

        # --- Compute response-level webhook metadata (u5hf, uelj, 8g9e) ---

        # notification_type: "final" when every returned buy is in a state that
        # will never produce more data (completed, rejected, canceled, failed —
        # NOT paused, which may resume), "scheduled" otherwise. Deriving from
        # NO_MORE_DATA_STATUSES instead of a hardcoded "completed" keeps a
        # rejected/canceled/failed buy from being promised a next report that
        # will never come (next_expected_at is "only present ... when
        # notification_type is not 'final'" per
        # get-media-buy-delivery-response.json-04f59d2d5).
        #
        # UNGRADED: the schema/storyboard describe "final" narrowly as "the
        # campaign completes" (optimization-reporting.mdx §Publisher Commitment).
        # Extending "final" to the other no-more-data terminals (rejected /
        # canceled / failed) is our reading of the same "no next_expected_at when
        # no more data" invariant, not a directly graded conformance step — no
        # storyboard exercises a rejected/canceled/failed buy's notification_type.
        if deliveries and all(enum_value(d.status) in NO_MORE_DATA_STATUSES for d in deliveries):
            notification_type = "final"
        elif deliveries:
            notification_type = "scheduled"
        else:
            notification_type = None

        # next_expected_at: set for non-final deliveries (default 24h interval)
        if notification_type and notification_type != "final":
            next_expected_at = datetime.now(UTC) + timedelta(hours=24)
        else:
            next_expected_at = None

        # Resolve campaign flight length (whole days) from the first target
        # buy so a ``unit=campaign`` attribution window echoes a concrete
        # day-count spanning the full flight (BR-RULE-092 INV-5).
        campaign_length_days: int | None = None
        if target_media_buys:
            first_buy = target_media_buys[0][1]
            cl_start = cast(date, first_buy.start_date)
            cl_end = cast(date, first_buy.end_date)
            campaign_length_days = (cl_end - cl_start).days

        attribution_window = _resolve_attribution_window(req, campaign_length_days)

        # Derived quotients — top-level aggregated_totals scalars per the
        # response schema (media-buy/get-media-buy-delivery-response.json defines
        # roas as "total conversion_value / total spend" and cost_per_acquisition
        # as "total spend / total conversions"). Conformance-ungraded on this
        # general delivery path (the storyboard value-grades them only in the
        # capability-gated performance_buy_flow[_roas]); locally verified by the
        # T-UC-004-aggregated-roas-and-cpa BDD scenario.
        # Spec semantics: roas = total conversion_value / total spend;
        # cost_per_acquisition = total spend / total conversions. Omitted (None) —
        # never zeroed — when inputs are absent or the denominator is zero.
        roas = total_conversion_value / total_spend if total_conversion_value is not None and total_spend > 0 else None
        cost_per_acquisition = (
            total_spend / total_conversions if total_conversions is not None and total_conversions > 0 else None
        )

        # Normalize advisory error codes to guaranteed-standard wire codes.
        advisory_errors = not_found_errors + adapter_errors + suppressed_stream_errors

        # The response-wide currency "may be used only when every monetary value in the response
        # has that denomination" (get-media-buy-delivery-response.json /properties/currency,
        # 3.2.7), so it is the rows' one currency, or absent. The legacy aggregated_totals sums
        # spend across the rows, and the schema's allOf/2 requires currency wherever it is present,
        # so it goes with the currency: a read whose rows share no one currency, or that has no
        # rows, carries neither.
        row_currencies = {delivery.currency for delivery in deliveries}
        currency = row_currencies.pop() if len(row_currencies) == 1 else None
        aggregated_totals = (
            AggregatedTotals(
                impressions=float(total_impressions),
                spend=total_spend,
                clicks=total_clicks,
                completed_views=None,
                conversions=total_conversions,
                conversion_value=total_conversion_value,
                roas=roas,
                cost_per_acquisition=cost_per_acquisition,
                media_buy_count=media_buy_count,
            )
            if currency is not None
            else None
        )

        # Create AdCP-compliant response
        response = GetMediaBuyDeliveryResponse(
            reporting_period={"start": reporting_period.start, "end": reporting_period.end},
            currency=currency,
            aggregated_totals=aggregated_totals,
            media_buy_deliveries=deliveries,
            attribution_window=attribution_window,
            errors=advisory_errors or None,
            notification_type=notification_type,
            next_expected_at=next_expected_at,
            message=f"Retrieved delivery data for {len(deliveries)} media buy{'s' if len(deliveries) != 1 else ''}."
            if deliveries
            else "No delivery data found for the specified period.",
        )

    _audit_delivery_failures(tenant.tenant_id, principal_id, delivery_failures)
    return response


def _row_totals(spend: float, impressions: int, reported: DeliveryTotals | None) -> DeliveryTotals:
    """A delivery row's ``totals``: *spend* and *impressions*, and what the ad server reported beside them.

    The one place the ad server's totals become the row's. Clicks, conversions, conversion value
    and viewability are the ad server's (*reported*; ``None`` for a buy no adapter reaches).
    ``ctr`` is derived as clicks / impressions and never copied: core/delivery-metrics.json
    (3.2.7) defines it as "Click-through rate (clicks/impressions)" with ``maximum: 1``, and GAM's
    ``average_ctr`` is a percentage.
    """
    clicks = reported.clicks if reported is not None else None
    return DeliveryTotals(
        impressions=impressions,
        spend=spend,
        clicks=clicks,
        ctr=clicks / impressions if clicks is not None and impressions > 0 else None,
        conversions=reported.conversions if reported is not None else None,
        conversion_value=reported.conversion_value if reported is not None else None,
        viewability=reported.viewability if reported is not None else None,
    )


def _audit_delivery_failures(tenant_id: str, principal_id: str, failures: list[tuple[str, Exception]]) -> None:
    """Write one audit record per failed adapter read (NFR-003), on the audit unit's own session.

    Runs after the delivery read's unit has closed, so the records commit on their own. A
    failure to write them is logged: the buyer still gets the delivery answer.
    """
    if not failures:
        return
    try:
        with AuditUoW(tenant_id) as audit:
            assert audit.audit_logs is not None
            for media_buy_id, error in failures:
                audit.audit_logs.record(
                    operation="adapter_delivery_failure",
                    principal_id=principal_id,
                    success=False,
                    error_message=str(error),
                    details=EntityRefDetails(media_buy_id=media_buy_id),
                )
    except Exception as audit_err:
        logger.error("Failed to write adapter failure audit log: %s", audit_err)


def _resolve_delivery_status_filter(
    status_filter: Any,
    valid_internal_statuses: set[str],
) -> list[str]:
    """Resolve status_filter to a list of internal status strings.

    Handles all possible status_filter representations:
    - None -> default to ["active"]
    - RootModel[list[MediaBuyStatus]] -> unwrap .root, convert each
    - list[MediaBuyStatus] -> convert each
    - Single MediaBuyStatus enum -> convert
    - Special "all" value (via .value attribute) -> all valid statuses

    ``enum_value`` unwraps a MediaBuyStatus to its wire string and passes plain
    strings through, so no per-representation converter is needed.
    """
    if not status_filter:
        return ["active"]

    # Unwrap RootModel (e.g., RootModel[list[MediaBuyStatus]])
    if isinstance(status_filter, RootModel):
        status_filter = status_filter.root

    # Handle list of statuses (plain list or unwrapped RootModel)
    if isinstance(status_filter, list):
        result: list[str] = []
        for s in status_filter:
            # The list holds non-None enum/str values, so enum_value never
            # returns None here (its None overload matches only a None
            # argument) — cast for mypy rather than a dead runtime guard.
            internal = cast(str, enum_value(s))
            if internal in valid_internal_statuses:
                result.append(internal)
        return result

    # Handle single enum value
    if isinstance(status_filter, MediaBuyStatus):
        return [enum_value(status_filter)]

    # Handle special values (e.g., "all" via mock or raw string)
    status_str = enum_value(status_filter)
    if status_str == "all":
        return list(valid_internal_statuses)

    return [status_str] if status_str in valid_internal_statuses else ["active"]


# -- Helper functions --
# The persisted-status -> canonical-status map and its date-refinement live in
# _media_buy_status.resolve_canonical_status — the single source of truth shared
# with get_media_buys (CLAUDE.md DRY invariant). This module consumes the
# canonical delivery vocabulary (CANONICAL_STATUSES) directly.


def _get_target_media_buys(
    req: GetMediaBuyDeliveryRequest,
    identity: ResolvedIdentity,
    repo: MediaBuyRepository,
    today: date,
) -> list[tuple[str, MediaBuy]]:
    """The caller's buys the request asks for and reaches (``get_by_principal``), each with its id.

    The status filter reads each buy's status at *today*, the status the read reports.
    """
    principal_id = identity.principal_id
    # The internal delivery filter vocabulary is exactly the canonical status
    # set (pending_creatives, pending_start, active, paused, completed,
    # rejected, canceled, plus delivery-only "failed").
    valid_internal_statuses = set(CANONICAL_STATUSES)

    # When specific IDs are provided without an explicit status_filter,
    # return all matching buys regardless of status (fetch-by-ID semantics).
    # The "active" default only applies when browsing (no specific IDs).
    has_explicit_ids = bool(req.media_buy_ids)
    if has_explicit_ids and not req.status_filter:
        filter_statuses = list(valid_internal_statuses)
    else:
        filter_statuses = _resolve_delivery_status_filter(req.status_filter, valid_internal_statuses)

    fetched_buys = repo.get_by_principal(
        principal_id, account_id=identity.account_id, media_buy_ids=req.media_buy_ids or None
    )

    # Filter on the persisted status (authoritative), date-refined at today, as the reported
    # status is.
    kept = [buy for buy in fetched_buys if resolve_canonical_status(buy, today) in filter_statuses]
    repo.load_packages(kept)
    return [(buy.media_buy_id, buy) for buy in kept]


def _resolve_attribution_window(
    req: GetMediaBuyDeliveryRequest,
    campaign_length_days: int | None,
) -> ResponseAttributionWindow:
    """Build the response attribution_window (BR-RULE-092).

    The AdCP response ``AttributionWindow`` requires a non-null ``model``.
    Semantics:

    - Buyer omits ``attribution_window`` -> seller applies and echoes its
      platform default model with no explicit lookback windows.
    - Buyer provides ``attribution_window`` -> the seller echoes the applied
      ``post_click`` / ``post_view`` lookback windows and the buyer's
      ``model`` when given, otherwise the platform default model.
    - A ``post_click`` whose unit is ``campaign`` resolves to the campaign
      flight length expressed in whole days (spans the full flight).
    """
    requested = req.attribution_window
    if requested is None:
        return ResponseAttributionWindow(model=PLATFORM_DEFAULT_ATTRIBUTION_MODEL)

    def _echo_duration(dur: Duration | None) -> Duration | None:
        if dur is None:
            return None
        if dur.unit == DurationUnit.campaign:
            # ``campaign`` spans the full flight — express it concretely in
            # days so the buyer sees the resolved lookback. Fall back to the
            # nominal interval when the flight length is unknown.
            days = campaign_length_days if campaign_length_days is not None else dur.interval
            return Duration(interval=max(days, 1), unit=DurationUnit.days)
        return Duration(interval=dur.interval, unit=dur.unit)

    model = requested.model or PLATFORM_DEFAULT_ATTRIBUTION_MODEL
    return ResponseAttributionWindow(
        post_click=_echo_duration(requested.post_click),
        post_view=_echo_duration(requested.post_view),
        model=model,
    )


_BREAKDOWN_SORTABLE_METRICS = {"impressions", "spend", "clicks"}


def _apply_breakdown_limit(entries: list[Any], dim: Any) -> tuple[list[Any], bool]:
    """Sort entries by the requested ``sort_by`` metric descending, then apply
    an optional ``limit``, returning the truncation flag.

    Spec (``get_media_buy_delivery.mdx`` §Truncation): rows are sorted by the
    requested ``sort_by`` metric descending before truncation.  Falls back to
    ``spend`` when the metric is unknown or unreported on these entries.

    The truncated flag MUST accompany the breakdown array whenever it is
    present — True when the limit cut rows, False when complete.
    (``get-media-buy-delivery-response.json``: ``by_*_truncated`` MUST field.)
    """
    # Resolve sort metric from the dimension's sort_by (a SortMetric enum).
    requested = getattr(dim, "sort_by", None)
    sort_metric = (getattr(requested, "value", None) or str(requested)) if requested else "spend"
    # Fall back to spend when the metric is unknown or unset on every entry.
    if not (
        sort_metric in _BREAKDOWN_SORTABLE_METRICS and any(getattr(e, sort_metric, None) is not None for e in entries)
    ):
        sort_metric = "spend"
    entries = sorted(entries, key=lambda e: getattr(e, sort_metric, 0) or 0, reverse=True)

    limit = getattr(dim, "limit", None)
    if limit is not None and len(entries) > limit:
        return entries[:limit], True
    return entries, False


def _build_placement_breakdown(
    placement_dim: Any,
    raw_placements: list[dict[str, Any]] | None,
    package_impressions: Any,
    package_spend: Any,
    package_clicks: Any,
) -> tuple[list[PlacementBreakdown] | None, bool | None]:
    """Build and sort the placement breakdown for a package.

    Returns ``(None, None)`` when the buyer did not request the ``placement``
    dimension. Otherwise returns ``(entries, truncated)`` where ``truncated``
    MUST accompany the array whenever it is present — True when the limit cut
    rows, False when complete.
    (``get-media-buy-delivery-response.json`` §by_placement_truncated;
    ``get_media_buy_delivery.mdx`` §Truncation.)

    - Uses the adapter's per-placement metrics, and INVENTS NOTHING when the adapter
      reports none. Three placements with the ids ``plc_a``/``plc_b``/``plc_c`` and a
      ``clicks`` value from a hardcoded 1% CTR used to be synthesized here, so that a
      ``sort_by=clicks`` request had a substantive ordering to grade. That ran in
      production: a buyer asking a GAM tenant for a placement breakdown received three
      placement identifiers that exist in no ad server and a click count nothing had
      measured. The rows the sort tests need now come from the mock adapter, which
      supplies them through ``simulate_breakdowns`` the way it already supplies
      ``by_geo`` and ``by_device_type`` -- test input belongs in a fixture, not in a
      production branch every tenant shares.
    - Omits rather than returning an empty array, matching
      ``_build_device_type_breakdown``: ``([], False)`` asserts a complete zero-row
      breakdown for a package that delivered impressions. The pin permits the omission --
      "unsupported dimensions are silently omitted from the response" -- and will stop
      permitting it only if ``supports_placement_breakdown`` is ever declared true, which
      no adapter can honour today.
    - Delegates sort + limit to ``_apply_breakdown_limit`` (spec §Truncation:
      rows sorted by ``sort_by`` descending, then truncated by ``limit``).
      When the seller does not report the requested metric on the breakdown
      (unknown field, or unset on every entry) it falls back to ``spend``.
      (``get_media_buy_delivery.mdx`` §Truncation / INV-6.)
    """
    if placement_dim is None:
        return None, None

    if not raw_placements:
        return None, None

    placements: list[PlacementBreakdown] = [PlacementBreakdown(**p) for p in raw_placements]
    return _apply_breakdown_limit(placements, placement_dim)


def _build_geo_breakdown(
    req: GetMediaBuyDeliveryRequest,
    package_impressions: Any,
    package_spend: Any,
    raw_geo: list[dict[str, Any]] | None = None,
) -> tuple[list[GeoBreakdown] | None, bool | None]:
    """Build the geo breakdown for a package.

    When the buyer requests a ``geo`` dimension the seller returns a geo
    breakdown. For ``metro``/``postal_area`` levels each entry MUST declare
    the classification ``system`` the seller used (the request requires it
    and the seller echoes the system it applied). For ``country``/``region``
    levels no classification system applies.

    Uses adapter-supplied ``raw_geo`` data when available; otherwise returns
    a single aggregate entry. Real adapters (and the mock adapter) populate
    ``AdapterPackageDelivery.by_geo`` to supply actual per-geo data including
    enough entries to trigger truncation when a limit is requested.

    Returns:
        (breakdown, truncated) — both None when geo dimension not requested.
        Spec (``get-media-buy-delivery-response.json``): ``by_geo_truncated``
        MUST accompany ``by_geo`` whenever it is present — True when the limit
        cut rows, False when complete.  (``get_media_buy_delivery.mdx``
        §Truncation.)
    """
    geo_dim = req.reporting_dimensions.geo if req.reporting_dimensions else None
    if geo_dim is None:
        return None, None

    geo_level = geo_dim.geo_level
    geo_level_str = enum_value(geo_level)

    system = geo_dim.system
    system_str: str | None = None
    if system is not None:
        system_str = enum_value(system)

    if raw_geo:
        entries: list[GeoBreakdown] = [GeoBreakdown(**d) for d in raw_geo]
    else:
        # No adapter data — return a single aggregate entry.
        # Real adapters supply per-geo rows via AdapterPackageDelivery.by_geo.
        entries = [
            GeoBreakdown(
                impressions=float(package_impressions or 0.0),
                spend=float(package_spend or 0.0),
                geo_level=geo_level_str,
                system=system_str,
                geo_code="aggregate",
            )
        ]

    limited, truncated = _apply_breakdown_limit(entries, geo_dim)
    return limited, truncated


def _build_device_type_breakdown(
    req: GetMediaBuyDeliveryRequest,
    package_impressions: Any,
    package_spend: Any,
    raw_device_type: list[dict[str, Any]] | None = None,
) -> tuple[list[DeviceTypeBreakdown] | None, bool | None]:
    """Build the device-type breakdown for a package.

    When the buyer requests a ``device_type`` dimension the seller returns a
    breakdown with one entry per device type that delivered impressions.
    Device types are a fixed small enum (desktop, mobile, tablet, ctv, dooh,
    unknown) so truncation is False in practice (no limit applied by default).

    Uses adapter-supplied ``raw_device_type`` data when available; otherwise
    omits the dimension (returns ``None, None``) rather than emitting an empty
    array — an empty array would assert a complete zero-row breakdown for a
    package that delivered impressions, contradicting the spec invariant that
    rows should sum to the package total.  Real adapters populate
    ``AdapterPackageDelivery.by_device_type`` to supply actual data.

    Returns:
        (breakdown, truncated) — both None when device_type dimension not
        requested OR when no adapter data is available.
        Spec (``get-media-buy-delivery-response.json``):
        ``by_device_type_truncated`` MUST accompany ``by_device_type``
        whenever it is present.  (``get_media_buy_delivery.mdx`` §Truncation.)
    """
    device_type_dim = req.reporting_dimensions.device_type if req.reporting_dimensions else None
    if device_type_dim is None:
        return None, None

    if raw_device_type:
        entries: list[DeviceTypeBreakdown] = [DeviceTypeBreakdown(**d) for d in raw_device_type]
    else:
        # No per-device data — omit the dimension rather than emit an empty
        # array, which would assert a complete zero-row breakdown for a package
        # that delivered impressions (rows must sum to the package total).
        return None, None

    limited, truncated = _apply_breakdown_limit(entries, device_type_dim)
    return limited, truncated


def _package_pricing(package_id: str, pricing_info: dict[str, Any] | None) -> dict[str, Any]:
    """The three pricing fields the pin REQUIRES on every ``by_package`` entry.

    ``get-media-buy-delivery-response.json`` lists ``pricing_model``, ``rate`` and
    ``currency`` in the item's ``required`` set and types all three non-nullable, so a
    delivery report that cannot state them is not a delivery report. They are read from
    ``MediaPackage.package_config["pricing_info"]``: the terms the seller stored for THIS
    package at create (both create paths write it), and ``by_package[].rate`` is "the
    agreed rate".

    Raises rather than defaulting. A package without its terms cannot state what it cost,
    and a seller that cannot say what a package cost must say so (GH #2130), not emit a
    report that looks complete. That row is a defect in the seller's store: the buyer cannot
    fix it and a retry reads the same row, so it is ``CONFIGURATION_ERROR``, terminal. An
    auction package's terms are complete without a ``rate``, because its rate is the
    effective rate from actual delivery. This report does not derive that yet, so it is
    refused separately (#2229). No pricing option is looked up instead: a
    ``pricing_option_id`` is unique only within its product (pricing-options/*.json), so a
    lookup by that id prices a package from whichever product's option shares it (#2377).
    """
    if pricing_info is not None:
        model, rate, currency = (
            pricing_info.get("pricing_model"),
            pricing_info.get("rate"),
            pricing_info.get("currency"),
        )
        if model is not None and rate is not None and currency is not None:
            return {"pricing_model": model, "rate": float(rate), "currency": currency}
        if pricing_info.get("is_fixed") is False:
            raise AdCPInternalError(details=EntityRefDetails(package_id=package_id))
    raise AdCPPersistedStateError(details=ConfigurationDetails(package_id=package_id), field="pricing_info")
