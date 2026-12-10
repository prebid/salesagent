"""The simulator's RFC operations, with reporting data supplied by its caller.

No seller database is imported here. The registered simulator receives its
persisted reporting source at construction, including across server processes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence, Set
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from src.adapters.gam.managers.targeting import refuse_technology_content_targeting
from src.adapters.naming import OrderNameIntent, order_name_intent
from src.core.adapter_transaction import register_vendor_after_commit, register_vendor_rollback
from src.core.adapter_types import (
    Activate,
    AssignmentToTraffic,
    Budget,
    BuyToPlace,
    Cancel,
    CreativePlan,
    CreativeTrafficSuccess,
    DeliveryReport,
    DeliveryRow,
    Flight,
    HeldAssociation,
    Pacing,
    PackageChange,
    PackageToPlace,
    Pause,
    Placement,
    Plan,
    PlanRefusal,
    PlatformCreative,
    SnapshotReport,
    Targeting,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPConfigurationError, AdCPValidationError
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    DeliveryStatus,
    DeliveryTotals,
    ReportingPeriod,
    Snapshot,
)
from src.services.ai.config import SellerAIConfig

SimulationSource = Callable[[str], AdapterGetMediaBuyDeliveryResponse | None]


def simulate_breakdowns(impressions: float, spend: float) -> tuple[list[dict], list[dict], list[dict]]:
    """Return deterministic geo + device_type + placement splits for mock delivery data.

    Weights are distinct and descending so sort/truncation behaviour is
    verifiable in tests.  Real adapters replace this with actual platform data.

    THE PLACEMENT SPLIT LIVES HERE RATHER THAN IN THE DELIVERY TOOL. It used to be
    synthesized inside ``_build_placement_breakdown`` whenever an adapter reported no
    per-placement rows, which gave the sort tests their multi-row input at the cost of
    returning three invented placement ids to every real tenant's buyers. Supplying it
    from the mock adapter puts the test input in a fixture and leaves the production path
    reporting only what an ad server actually said. ``clicks`` is populated for the same
    reason it was before -- so ``sort_by=clicks`` is a substantive ordering rather than a
    vacuous all-null sort -- but now only for a tenant that chose the mock adapter.

    Returns:
        (geo, device_type, placement) — raw dicts ready for AdapterPackageDelivery.
    """
    device_type = [
        {"device_type": "mobile", "impressions": impressions * 0.50, "spend": spend * 0.50},
        {"device_type": "desktop", "impressions": impressions * 0.35, "spend": spend * 0.35},
        {"device_type": "tablet", "impressions": impressions * 0.15, "spend": spend * 0.15},
    ]
    _geo_codes = ["US", "GB", "DE", "FR", "CA", "AU", "JP", "BR", "IN", "MX"]
    _geo_weights = [0.30, 0.15, 0.12, 0.10, 0.08, 0.07, 0.06, 0.05, 0.04, 0.03]
    geo = [
        {
            "geo_code": geo_code,
            "geo_level": "country",
            "impressions": impressions * weight,
            "spend": spend * weight,
        }
        for geo_code, weight in zip(_geo_codes, _geo_weights, strict=False)
    ]
    placement = [
        {
            "placement_id": placement_id,
            "impressions": impressions * weight,
            "spend": spend * weight,
            "clicks": round(impressions * weight * 0.01, 4),
        }
        for weight, placement_id in ((0.5, "plc_a"), (0.3, "plc_b"), (0.2, "plc_c"))
    ]
    return geo, device_type, placement


BUILTIN_CATALOG = (
    ("placement", "homepage_top", "Homepage Top Banner"),
    ("placement", "homepage_sidebar", "Homepage Sidebar"),
    ("placement", "article_inline", "Article Inline"),
    ("placement", "article_sidebar_sticky", "Article Sidebar Sticky"),
    ("placement", "category_top", "Category Page Banner"),
    ("placement", "mobile_interstitial", "Mobile Interstitial"),
    ("placement", "video_preroll", "Video Pre-roll"),
    ("ad_unit", "/", "Homepage"),
    ("ad_unit", "/article/*", "Article Pages"),
    ("ad_unit", "/category/*", "Category Pages"),
    ("ad_unit", "/video/*", "Video Pages"),
    ("ad_unit", "/sports", "Sports Section"),
    ("ad_unit", "/business", "Business Section"),
    ("ad_unit", "/technology", "Tech Section"),
)


class MockBuyPlan(Plan):
    buy: BuyToPlace[Any]
    naming: OrderNameIntent


class MockUpdatePlan(UpdatePlan):
    placed: Placement
    changes: tuple[PackageChange, ...]


class MockCreativePlan(CreativePlan):
    placed: Placement
    assignments: tuple[AssignmentToTraffic, ...]


# This is the simulated VENDOR's process-local state, never the source of a
# persisted delivery seed. The source injected below owns cross-process reads.
_bookings: dict[tuple[str, str], dict[str, Any]] = {}


def _key(placed: Placement) -> tuple[str, str]:
    return placed.connection_id, placed.media_buy_id


def _package_problems(package: PackageToPlace[Any], supported_pricing: Set[str]) -> list[ErrorProblem]:
    problems = []
    model = package.pricing.option.pricing_model
    if model not in supported_pricing:
        problems.append(
            ErrorProblem(
                code=ErrorCode.UNSUPPORTED_FEATURE,
                subject_type="package",
                subject_id=package.package_id,
                package_id=package.package_id,
                field="pricing_option_id",
                rejected_value=model,
                accepted_values=sorted(value.upper() for value in supported_pricing),
            )
        )
    limit = 100_000_000 if model in {"cpcv", "cpv", "cpp"} else 1_000_000
    if package.volume > limit:
        problems.append(
            ErrorProblem(
                code=ErrorCode.VALIDATION_ERROR,
                subject_type="package",
                subject_id=package.package_id,
                package_id=package.package_id,
                field="impressions",
                rejected_value=str(package.volume),
            )
        )
    if package.targeting_overlay is not None:
        try:
            refuse_technology_content_targeting(package.targeting_overlay)
        except AdCPCapabilityNotSupportedError as fault:
            assert fault.details is not None  # The shared refusal always carries its capability.
            problems.append(
                ErrorProblem(
                    code=fault.error_code,
                    subject_type="package",
                    subject_id=package.package_id,
                    package_id=package.package_id,
                    field=fault.details.capability,
                    rejected_value=fault.details.rejected_value,
                )
            )
    return problems


def plan_buy(
    buy: BuyToPlace[Any], *, supported_pricing: Set[str], order_name_template: str | None = None
) -> MockBuyPlan | PlanRefusal:
    problems = []
    if buy.start_time != "asap" and buy.start_time >= buy.end_time:
        problems.append(
            ErrorProblem(code=ErrorCode.VALIDATION_ERROR, field="end_time", rejected_value=buy.end_time.isoformat())
        )
    if buy.total_budget <= 0 or buy.total_budget > 1_000_000:
        problems.append(
            ErrorProblem(code=ErrorCode.VALIDATION_ERROR, field="budget", rejected_value=str(buy.total_budget))
        )
    for package in buy.packages:
        problems.extend(_package_problems(package, supported_pricing))
    return (
        PlanRefusal(problems=tuple(problems))
        if problems
        else MockBuyPlan(buy=buy, naming=order_name_intent(buy, order_name_template))
    )


def execute_buy(plan: Plan, *, tenant_ai_config: SellerAIConfig, tenant_id: str, principal_id: str) -> Placement:
    from src.adapters.mock_ad_server import MockProductConfig

    if not isinstance(plan, MockBuyPlan):
        raise AdCPConfigurationError(field="plan")
    buy = plan.buy
    key = (buy.connection_id, buy.media_buy_id)
    if key in _bookings:
        if _bookings[key].get("plan_hash") != plan.content_hash:
            from src.core.exceptions import AdCPConflictError

            raise AdCPConflictError(field="plan")
        return _bookings[key]["placement"]
    now = datetime.now(UTC)
    if buy.end_time <= now:
        raise AdCPValidationError(field="end_time")
    name = plan.naming.render(tenant_ai_config, now)
    placed = Placement(
        connection_id=buy.connection_id,
        media_buy_id=buy.media_buy_id,
        advertiser_id=buy.advertiser_id,
        order_id=f"mock:{buy.connection_id}:{buy.media_buy_id}",
        line_items={p.package_id: (f"mock:{buy.media_buy_id}:{p.package_id}",) for p in buy.packages},
        creative_deadline=now + timedelta(days=2),
    )
    start_time = now if buy.start_time == "asap" else buy.start_time
    _bookings[key] = {
        "buy": buy,
        "plan_hash": plan.content_hash,
        "placement": placed,
        "name": name,
        "start_time": start_time,
        "end_time": buy.end_time,
        "active": False,
        "packages": {p.package_id: {"budget": p.budget, "volume": p.volume, "paused": p.paused} for p in buy.packages},
        "assignments": {},
    }
    register_vendor_rollback(lambda: _bookings.pop(key, None))
    # Restart recovers buy-level simulation settings from its first booked product, too.
    config = buy.packages[0].product_config if buy.packages else None
    if isinstance(config, MockProductConfig) and config.delivery_simulation.enabled:
        from src.services.delivery_simulator import delivery_simulator

        register_vendor_after_commit(
            partial(
                delivery_simulator.start_simulation,
                media_buy_id=buy.media_buy_id,
                tenant_id=tenant_id,
                principal_id=principal_id,
                start_time=start_time,
                end_time=buy.end_time,
                total_budget=float(buy.total_budget),
                time_acceleration=config.delivery_simulation.time_acceleration,
                update_interval_seconds=config.delivery_simulation.update_interval_seconds,
            )
        )
    return placed


def _scope(placed: Placement, package_ids: Sequence[str | None]) -> PlanRefusal | None:
    problems = tuple(
        ErrorProblem(code=ErrorCode.PACKAGE_NOT_FOUND, field="package_id")
        for package_id in package_ids
        if package_id is not None and package_id not in placed.line_items
    )
    return PlanRefusal(problems=problems) if problems else None


def plan_update(placed: Placement, changes: Sequence[PackageChange]) -> MockUpdatePlan | PlanRefusal:
    refusal = _scope(placed, [getattr(change, "package_id", None) for change in changes])
    return refusal or MockUpdatePlan(placed=placed, changes=tuple(changes))


def _restore(key: tuple[str, str], previous: dict[str, Any] | None) -> None:
    if previous is None:
        _bookings.pop(key, None)
    else:
        _bookings[key] = previous


def execute_update(plan: UpdatePlan, *, before_change: Callable[[PackageChange], None] | None = None) -> Placement:
    if not isinstance(plan, MockUpdatePlan):
        raise AdCPConfigurationError(field="plan")
    key = _key(plan.placed)
    previous = deepcopy(_bookings.get(key))
    state: dict[str, Any] = (
        deepcopy(previous) if previous is not None else {"packages": {}, "assignments": {}, "active": False}
    )
    for change in plan.changes:
        if before_change is not None:
            before_change(change)
        if isinstance(change, Activate):
            state["active"] = True
            continue
        package_id = change.package_id
        targets = plan.placed.line_items if package_id is None else {package_id: plan.placed.line_items[package_id]}
        if isinstance(change, Flight) and package_id is None:
            state["start_time"] = datetime.now(UTC) if change.start_time == "asap" else change.start_time
            state["end_time"] = change.end_time
        for selected in targets:
            package = state["packages"].setdefault(selected, {})
            if isinstance(change, Budget):
                package.update(budget=change.budget, volume=change.volume)
            elif isinstance(change, Pause):
                package["paused"] = change.paused
            elif isinstance(change, Cancel):
                package["cancelled"] = True
            elif isinstance(change, Flight):
                package.update(start_time=change.start_time, end_time=change.end_time)
            elif isinstance(change, Targeting):
                package["targeting"] = change.targeting_overlay
            elif isinstance(change, Pacing):
                package["pacing"] = change.pacing
    _bookings[key] = state
    register_vendor_rollback(lambda: _restore(key, previous))
    return plan.placed


def plan_creatives(placed: Placement, assignments: Sequence[AssignmentToTraffic]) -> MockCreativePlan | PlanRefusal:
    refusal = _scope(placed, [assignment.package_id for assignment in assignments])
    if refusal is not None:
        return refusal
    held: list[HeldAssociation] = []
    prior = _bookings.get(_key(placed), {}).get("assignments", {})
    for assignment in assignments:
        if assignment.serving:
            continue
        creative_id = assignment.creative.creative_id
        held.extend(
            hold
            for hold in placed.held_associations
            if hold.package_id == assignment.package_id and hold.creative_id == creative_id
        )
        previous = prior.get((assignment.package_id, creative_id))
        if previous is not None and previous["serving"]:
            held.extend(
                HeldAssociation(
                    package_id=assignment.package_id,
                    creative_id=creative_id,
                    line_item_id=line_id,
                    platform_creative_id=platform.platform_creative_id,
                )
                for line_id in placed.line_items[assignment.package_id]
                for platform in previous["platforms"]
            )
    return MockCreativePlan(placed=placed, assignments=tuple(assignments), held_associations=tuple(dict.fromkeys(held)))


def execute_creatives(plan: CreativePlan) -> Sequence[TraffickedCreative]:
    if not isinstance(plan, MockCreativePlan):
        raise AdCPConfigurationError(field="plan")
    key = _key(plan.placed)
    previous = deepcopy(_bookings.get(key))
    state: dict[str, Any] = (
        deepcopy(previous) if previous is not None else {"packages": {}, "assignments": {}, "active": False}
    )
    results = []
    for assignment in plan.assignments:
        creative_id = assignment.creative.creative_id
        platforms = tuple(item.model_copy(update={"outdated": False}) for item in assignment.platform_creatives)
        if not platforms:
            platforms = tuple(
                PlatformCreative(platform_creative_id=f"mock:{creative_id}:{size.width}x{size.height}", size=size)
                for size in assignment.creative.sizes
            ) or (PlatformCreative(platform_creative_id=f"mock:{creative_id}"),)
        state["assignments"][(assignment.package_id, creative_id)] = {
            "assignment": assignment,
            "platforms": platforms,
            "serving": assignment.serving,
        }
        held = tuple(
            hold
            for hold in plan.held_associations
            if hold.package_id == assignment.package_id and hold.creative_id == creative_id
        )
        results.append(
            TraffickedCreative(
                package_id=assignment.package_id,
                creative_id=creative_id,
                outcome=CreativeTrafficSuccess(platform_creatives=platforms, held_associations=held),
            )
        )
    _bookings[key] = state
    register_vendor_rollback(lambda: _restore(key, previous))
    return results


def report(placed: Placement, period: ReportingPeriod, source: SimulationSource | None) -> DeliveryReport:
    seeded = source(placed.media_buy_id) if source is not None else None
    if seeded is not None:
        by_package = {row.package_id: row for row in seeded.by_package}
        rows = {}
        for package_id, ids in placed.line_items.items():
            package = by_package.get(package_id)
            if not ids or package is None:
                continue
            # The simulator books one line item per package. A seed describes
            # that package once, never once for every external identifier.
            rows[ids[0]] = DeliveryRow(
                metrics=DeliveryTotals(impressions=package.impressions, spend=package.spend),
                by_placement=tuple(package.by_placement or ()),
                by_geo=tuple(package.by_geo or ()),
                by_device_type=tuple(package.by_device_type or ()),
            )
        return DeliveryReport(
            rows=rows,
            currency=seeded.currency,
            totals=seeded.totals,
            daily_breakdown=tuple(seeded.daily_breakdown or ()),
            expected_availability=seeded.expected_availability,
        )
    state = _bookings.get(_key(placed), {})
    buy = state.get("buy")
    now = datetime.now(UTC)
    start, end = state.get("start_time"), state.get("end_time")
    progress = (
        0.0
        if start is None or end is None or now <= start
        else min(1.0, (now - start).total_seconds() / max(1.0, (end - start).total_seconds()))
    )
    rows = {}
    for package_id, ids in placed.line_items.items():
        package = state.get("packages", {}).get(package_id, {})
        fraction = (
            progress if state.get("active") and not package.get("paused") and not package.get("cancelled") else 0.0
        )
        impressions, spend = int(package.get("volume", 0) * fraction), float(package.get("budget", 0)) * fraction
        if ids:
            geo, device, placement = simulate_breakdowns(impressions, spend)
            rows[ids[0]] = DeliveryRow(
                metrics=DeliveryTotals(impressions=impressions, spend=spend),
                by_geo=tuple(geo),
                by_device_type=tuple(device),
                by_placement=tuple(placement),
            )
    totals = DeliveryTotals(
        impressions=sum(row.metrics.impressions for row in rows.values()),
        spend=sum(row.metrics.spend for row in rows.values()),
    )
    return DeliveryReport(rows=rows, totals=totals, currency=buy.currency if buy is not None else "USD")


def snapshot(placed: Sequence[Placement], source: SimulationSource | None) -> SnapshotReport:
    now = datetime.now(UTC)
    rows: dict[str, Snapshot | None] = {}
    for placement in placed:
        metrics = report(placement, ReportingPeriod(start=now, end=now), source)
        if metrics.expected_availability is not None:
            for line_ids in placement.line_items.values():
                rows.update(dict.fromkeys(line_ids))
        for line_item_id, row in metrics.rows.items():
            rows[line_item_id] = Snapshot(
                as_of=now,
                impressions=row.metrics.impressions,
                spend=row.metrics.spend,
                clicks=row.metrics.clicks,
                delivery_status=DeliveryStatus.delivering if row.metrics.impressions else DeliveryStatus.not_delivering,
                staleness_seconds=0,
            )
    return SnapshotReport(rows=rows)
