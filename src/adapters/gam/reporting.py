"""Vendor-line-item reporting and snapshots; no seller persistence access."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from src.adapters.gam.buy_execution import _lines
from src.adapters.gam.client import GAMClientManager, safe_get
from src.adapters.gam.update_execution import _order
from src.adapters.gam_data_freshness import GAMDataFreshnessValidator
from src.adapters.gam_reporting_service import GAMReportingService, ReportingData
from src.core.adapter_types import DeliveryReport, DeliveryRow, Placement, SnapshotReport
from src.core.schemas import DeliveryStatus, DeliveryTotals, ReportingPeriod, Snapshot


def report(placed: Placement, period: ReportingPeriod, manager: GAMClientManager) -> DeliveryReport:
    _order(manager, placed)
    network = manager.get_service("NetworkService").getCurrentNetwork()
    zone = network["timeZone"]
    service = GAMReportingService(manager.get_client(), network_timezone=zone)
    query = service._build_report_query(
        ["DATE", "LINE_ITEM_ID"], period.start, period.end, advertiser_id=placed.advertiser_id, order_id=placed.order_id
    )
    data = service._process_report_data(service._run_report(query), "daily", zone)
    owned = {identity for ids in placed.line_items.values() for identity in ids}
    totals: dict[str, dict[str, float]] = {identity: {"impressions": 0, "clicks": 0, "spend": 0} for identity in owned}
    daily: dict[str, dict[str, Any]] = {}
    for row in data:
        identity = str(row.get("line_item_id", ""))
        if identity not in totals:
            continue
        for key in ("impressions", "clicks", "spend"):
            totals[identity][key] += row.get(key, 0) or 0
        day = row.get("timestamp")
        if day is not None:
            point = daily.setdefault(str(day)[:10], {"date": str(day)[:10], "impressions": 0, "spend": 0})
            point["impressions"] += row.get("impressions", 0) or 0
            point["spend"] += row.get("spend", 0) or 0
    rows = {identity: DeliveryRow(metrics=DeliveryTotals(**values)) for identity, values in totals.items()}
    aggregate = DeliveryTotals(
        impressions=sum(row.metrics.impressions for row in rows.values()),
        spend=sum(row.metrics.spend for row in rows.values()),
        clicks=sum(row.metrics.clicks or 0 for row in rows.values()),
    )
    observed = ReportingData(
        data=data,
        start_date=period.start,
        end_date=period.end,
        requested_timezone=zone,
        data_timezone=zone,
        data_valid_until=service._calculate_data_validity("today", zone),
        query_type="custom",
        dimensions=["DATE", "LINE_ITEM_ID"],
        metrics={},
    )
    _, expected = GAMDataFreshnessValidator.should_retry_later(observed, period.end, zone)
    return DeliveryReport(
        rows=rows,
        currency=network["currencyCode"],
        totals=aggregate,
        daily_breakdown=tuple(daily[key] for key in sorted(daily)),
        expected_availability=expected,
    )


def snapshot(placed: Sequence[Placement], manager: GAMClientManager) -> SnapshotReport:
    rows: dict[str, Snapshot | None] = {}
    now = datetime.now(UTC)
    for placement in placed:
        _order(manager, placement)
        owned = {identity for ids in placement.line_items.values() for identity in ids}
        for row in _lines(manager, placement.order_id):
            identity = str(safe_get(row, "id"))
            if identity not in owned:
                continue
            stats = safe_get(row, "stats")
            if stats is None:
                rows[identity] = None
                continue
            impressions = float(safe_get(stats, "impressionsDelivered", 0) or 0)
            clicks = float(safe_get(stats, "clicksDelivered", 0) or 0)
            cost = safe_get(row, "costPerUnit")
            amount = float(safe_get(cost, "microAmount", 0) or 0) / 1_000_000
            kind = safe_get(row, "costType")
            spend = impressions / 1000 * amount if kind in {"CPM", "VCPM"} else clicks * amount if kind == "CPC" else 0
            status = safe_get(row, "status")
            delivery_status = {
                "DELIVERING": DeliveryStatus.delivering,
                "READY": DeliveryStatus.not_delivering,
                "COMPLETED": DeliveryStatus.completed,
                "EXHAUSTED": DeliveryStatus.budget_exhausted,
            }.get(status)
            rows[identity] = Snapshot(
                as_of=now,
                impressions=impressions,
                spend=spend,
                clicks=clicks,
                staleness_seconds=0,
                delivery_status=delivery_status,
                currency=safe_get(cost, "currencyCode"),
            )
    return SnapshotReport(rows=rows)
