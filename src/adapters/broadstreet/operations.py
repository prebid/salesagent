"""Broadstreet campaign operations on an explicit advertiser and persisted placement."""

from builtins import ExceptionGroup
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import JsonValue

from src.adapters.broadstreet.client import BroadstreetClient
from src.adapters.broadstreet.schemas import BroadstreetProductConfig
from src.adapters.campaign_booking import creative_deadline
from src.core.adapter_transaction import register_vendor_rollback
from src.core.adapter_types import (
    Activate,
    AssignmentToTraffic,
    BuyToPlace,
    Cancel,
    CatalogEntry,
    CreativePlan,
    DeliveryReport,
    DeliveryRow,
    Flight,
    PackageChange,
    PartialPlacementFault,
    Pause,
    Placement,
    Plan,
    PlanRefusal,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPAdapterError, AdCPConfigurationError, AdCPInternalError, AdCPSalesAgentError
from src.core.placement_reporting import delivery_totals
from src.core.schemas import DeliveryTotals, ReportingPeriod, Snapshot


class CampaignPlan(Plan):
    buy: BuyToPlace[BroadstreetProductConfig]
    name: str


class CampaignUpdate(UpdatePlan):
    placed: Placement
    changes: tuple[Pause | Cancel | Activate | Flight, ...]


def _identifier(row: dict[str, Any], field: str) -> str:
    value = row.get("id")
    if value is None:
        value = row.get("Id")
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise AdCPConfigurationError(field=field)
    return str(value)


def catalog(client: BroadstreetClient) -> Iterator[CatalogEntry]:
    for zone in client.get_zones():
        yield CatalogEntry(kind="zone", object_id=_identifier(zone, "zone_id"), name=zone.get("name") or zone["Name"])


_PRICING = frozenset({"cpm", "flat_rate"})


def pricing_models() -> set[str]:
    return set(_PRICING)


def _unsupported(subject: str, package_id: str | None = None) -> ErrorProblem:
    return ErrorProblem(
        code=ErrorCode.UNSUPPORTED_FEATURE, field=subject, subject_type="package", subject_id=package_id
    )


def _creative_refusal(creative_id: str, package_id: str) -> ErrorProblem:
    return ErrorProblem(
        code=ErrorCode.UNSUPPORTED_FEATURE,
        field="creatives",
        subject_type="creative",
        subject_id=creative_id,
        package_id=package_id,
    )


def plan_buy(buy: BuyToPlace[BroadstreetProductConfig]) -> CampaignPlan | PlanRefusal:
    problems: list[ErrorProblem] = []
    for package in buy.packages:
        if not package.product_config.get_zone_ids():
            problems.append(
                ErrorProblem(
                    code=ErrorCode.CONFIGURATION_ERROR,
                    field="targeted_zone_ids",
                    subject_type="product",
                    subject_id=package.product_id,
                )
            )
        if package.pricing.option.pricing_model not in _PRICING:
            problems.append(_unsupported("pricing_model", package.package_id))
        if package.targeting_overlay is not None:
            problems.append(_unsupported("targeting_overlay", package.package_id))
        if package.paused:
            problems.append(_unsupported("paused", package.package_id))
        problems.extend(_creative_refusal(creative.creative_id, package.package_id) for creative in package.creatives)
    if problems:
        return PlanRefusal(problems=tuple(problems))
    # A PO can have more than one buy. The seller buy ID and connection identify this booking.
    return CampaignPlan(buy=buy, name=f"AdCP-{buy.connection_id}-{buy.media_buy_id}")


def _placement(plan: CampaignPlan, campaign: dict[str, Any]) -> Placement:
    buy = plan.buy
    # A zone is inventory, not a booked placement. Broadstreet creates the latter
    # when an operator attaches an advertisement to a campaign and zone.
    return Placement(
        connection_id=buy.connection_id,
        media_buy_id=buy.media_buy_id,
        advertiser_id=buy.advertiser_id,
        order_id=_identifier(campaign, "campaign_id"),
        creative_deadline=creative_deadline(campaign.get("created_at")),
        line_items={p.package_id: () for p in buy.packages},
    )


def _existing(client: BroadstreetClient, plan: CampaignPlan) -> Placement | None:
    matches = [row for row in client.list_campaigns(plan.buy.advertiser_id) if row["name"] == plan.name]
    if len(matches) > 1:
        raise AdCPConfigurationError(field="campaign_id")
    return _placement(plan, matches[0]) if matches else None


def execute_buy(client: BroadstreetClient, plan: Plan) -> Placement:
    if not isinstance(plan, CampaignPlan):
        raise AdCPConfigurationError(field="plan")
    existing = _existing(client, plan)
    if existing is not None:
        return existing
    buy = plan.buy
    start = datetime.now(UTC) if buy.start_time == "asap" else buy.start_time
    try:
        row = client.create_campaign(
            buy.advertiser_id, plan.name, start.isoformat(), buy.end_time.isoformat(), paused=True
        )
        placed = _placement(plan, row)
    except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as cause:
        # A failed response can follow an accepted create. Find this call's
        # campaign by its external name before surfacing a failed booking.
        partial = None
        try:
            partial = _existing(client, plan)
            if partial is not None:
                client.delete_campaign(partial.advertiser_id, partial.order_id)
        except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as restore:
            fault = PartialPlacementFault(
                ExceptionGroup("Campaign creation and reconciliation failed", [cause, restore]),
                partial=partial,
                uncompensated=(partial,) if partial is not None else (),
            )
            raise AdCPInternalError(internal_detail=fault) from fault
        compensated = (partial,) if partial is not None else ()
        if isinstance(cause, AdCPSalesAgentError):
            # Preserve the client's wire classification and retry metadata. A missing
            # campaign on this read cannot prove that the create was never accepted.
            detail = cause.internal_detail or LookupError(plan.name)
            cause.internal_detail = PartialPlacementFault(detail, partial=partial, compensated=compensated)
            raise
        fault = PartialPlacementFault(cause, partial=partial, compensated=compensated)
        raise AdCPAdapterError(internal_detail=fault) from fault
    register_vendor_rollback(lambda: client.delete_campaign(placed.advertiser_id, placed.order_id))
    return placed


def plan_update(placed: Placement, changes: Sequence[PackageChange]) -> CampaignUpdate | PlanRefusal:
    accepted: list[Pause | Cancel | Activate | Flight] = []
    problems: list[ErrorProblem] = []
    for change in changes:
        if isinstance(change, Activate):
            accepted.append(change)
        elif change.package_id is not None and change.package_id not in placed.line_items:
            problems.append(
                ErrorProblem(code=ErrorCode.PACKAGE_NOT_FOUND, subject_type="package", subject_id=change.package_id)
            )
        elif isinstance(change, (Pause, Cancel, Flight)) and (change.package_id is None or len(placed.line_items) == 1):
            accepted.append(change)
        else:
            problems.append(_unsupported(change.kind, change.package_id))
    return PlanRefusal(problems=tuple(problems)) if problems else CampaignUpdate(placed=placed, changes=tuple(accepted))


def execute_update(client: BroadstreetClient, plan: UpdatePlan) -> Placement:
    if not isinstance(plan, CampaignUpdate):
        raise AdCPConfigurationError(field="plan")
    placed = plan.placed
    updates: dict[str, JsonValue] = {}
    for change in plan.changes:
        if isinstance(change, Flight):
            start = datetime.now(UTC) if change.start_time == "asap" else change.start_time
            updates.update(start_date=start.isoformat(), end_date=change.end_time.isoformat())
        else:
            updates["paused"] = isinstance(change, Cancel) or (isinstance(change, Pause) and change.paused)
            if isinstance(change, Cancel):
                updates["archived"] = True
    if not updates:
        return placed
    current = client.get_campaign(placed.order_id)
    previous = {field: current[field] for field in updates}
    if previous == updates:
        return placed

    def restore() -> None:
        observed = client.get_campaign(placed.order_id)
        delta = {
            key: value for key, value in previous.items() if observed[key] == updates[key] and value != updates[key]
        }
        if delta:
            try:
                client.update_campaign(placed.order_id, delta)
            except (AdCPSalesAgentError, ValueError, KeyError, TypeError):
                # The undo can also succeed before its response is lost.
                observed = client.get_campaign(placed.order_id)
                if any(observed[key] != value for key, value in previous.items()):
                    raise
                return
        if any(observed[key] != value and key not in delta for key, value in previous.items()):
            raise AdCPAdapterError()

    try:
        client.update_campaign(placed.order_id, updates)
    except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as cause:
        try:
            restore()
        except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as undo:
            fault = PartialPlacementFault(
                ExceptionGroup("Campaign update and restoration failed", [cause, undo]),
                partial=placed,
                uncompensated=(placed,),
            )
            raise AdCPInternalError(internal_detail=fault) from fault
        raise
    register_vendor_rollback(restore)
    return placed


def plan_creatives(assignments: Sequence[AssignmentToTraffic]) -> CreativePlan | PlanRefusal:
    if assignments:
        return PlanRefusal(problems=tuple(_creative_refusal(a.creative.creative_id, a.package_id) for a in assignments))
    return CreativePlan()


def execute_creatives(plan: CreativePlan) -> Sequence[TraffickedCreative]:
    # The only executable plan on this seller-managed route has no assignments.
    if type(plan) is not CreativePlan:
        raise AdCPConfigurationError(field="plan")
    return ()


def report(client: BroadstreetClient, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
    response = client.campaign_records(placed.order_id, period.start.date().isoformat(), period.end.date().isoformat())
    records = response["records"]
    currency = response.get("currency")
    owned = {key for keys in placed.line_items.values() for key in keys}
    by_id: dict[str, list[DeliveryTotals]] = {}
    metrics = []
    for record in records:
        if currency is None:
            currency = record.get("currency")
        if record.get("currency", currency) != currency:
            raise AdCPConfigurationError(field="currency")
        row = DeliveryTotals(impressions=record["impressions"], spend=record["spend"], clicks=record.get("clicks"))
        metrics.append(row)
        key = str(record.get("placement_id", ""))
        if key in owned:
            by_id.setdefault(key, []).append(row)
    if currency is None:
        currency = client.get_campaign(placed.order_id).get("currency")
    if not currency:
        raise AdCPConfigurationError(field="currency")

    return DeliveryReport(
        rows={key: DeliveryRow(metrics=delivery_totals(rows)) for key, rows in by_id.items()},
        totals=delivery_totals(metrics),
        currency=currency,
    )


def snapshot(client: BroadstreetClient, placements: Sequence[Placement]) -> SnapshotReport:
    now = datetime.now(UTC)
    rows = {}
    for placed in placements:
        if not any(placed.line_items.values()):
            continue
        campaign = client.get_campaign(placed.order_id)
        period = ReportingPeriod(start=campaign["start_date"], end=now)
        result = report(client, placed, period)
        for key, row in result.rows.items():
            if row.metrics.impressions is None or row.metrics.spend is None:
                raise AdCPConfigurationError(field="records")
            rows[key] = Snapshot(
                as_of=now,
                staleness_seconds=0,
                impressions=row.metrics.impressions,
                spend=row.metrics.spend,
                clicks=row.metrics.clicks,
                currency=result.currency,
            )
    return SnapshotReport(rows=rows)
