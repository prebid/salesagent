"""Join each connection's vendor report through the placement that requested it."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from src.core.adapter_types import DeliveryReport, DeliveryRow, Placement, SnapshotReport
from src.core.schemas import DeliveryTotals, Snapshot


def _package_rows[T](placed: Placement, rows: Mapping[str, T]) -> Iterable[tuple[str, list[T]]]:
    for package_id, vendor_ids in placed.line_items.items():
        if vendor_ids:
            yield package_id, [rows[vendor_id] for vendor_id in vendor_ids if vendor_id in rows]


def _optional_sum(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def delivery_totals(rows: Sequence[DeliveryTotals]) -> DeliveryTotals:
    if any(row.impressions is None or row.spend is None for row in rows):
        raise ValueError("A delivery report requires impressions and spend")
    if len(rows) == 1:
        return rows[0]
    return DeliveryTotals(
        impressions=sum(row.impressions or 0 for row in rows),
        spend=sum(row.spend or 0 for row in rows),
        clicks=_optional_sum(row.clicks for row in rows),
        conversions=_optional_sum(row.conversions for row in rows),
        conversion_value=_optional_sum(row.conversion_value for row in rows),
    )


def package_delivery(reports: Iterable[tuple[Placement, DeliveryReport]]) -> dict[str, DeliveryRow]:
    grouped: dict[str, list[DeliveryRow]] = defaultdict(list)
    for placed, report in reports:
        for package_id, rows in _package_rows(placed, report.rows):
            grouped[package_id].extend(rows)
    return {
        package_id: DeliveryRow(
            metrics=delivery_totals([row.metrics for row in rows]),
            by_placement=tuple(item for row in rows for item in row.by_placement),
            by_geo=tuple(item for row in rows for item in row.by_geo),
            by_device_type=tuple(item for row in rows for item in row.by_device_type),
        )
        for package_id, rows in grouped.items()
    }


def _package_snapshot(rows: list[Snapshot], observed_at: datetime) -> Snapshot:
    if len(rows) == 1:
        return rows[0]
    currencies = {row.currency for row in rows if row.currency is not None}
    if len(currencies) > 1:
        raise ValueError("A package snapshot cannot sum spend in different currencies")
    statuses = {row.delivery_status for row in rows}
    return Snapshot(
        as_of=min((row.as_of for row in rows), default=observed_at),
        staleness_seconds=max((row.staleness_seconds for row in rows), default=0),
        impressions=sum(row.impressions for row in rows),
        spend=sum(row.spend for row in rows),
        clicks=_optional_sum(row.clicks for row in rows),
        currency=next(iter(currencies), None),
        delivery_status=statuses.pop() if len(statuses) == 1 else None,
    )


def package_snapshots(
    reports: Iterable[tuple[Placement, SnapshotReport]], observed_at: datetime
) -> dict[str, dict[str, Snapshot]]:
    grouped: dict[tuple[str, str], list[Snapshot | None]] = defaultdict(list)
    for placed, report in reports:
        for package_id, rows in _package_rows(placed, report.rows):
            grouped[placed.media_buy_id, package_id].extend(rows)
    result: dict[str, dict[str, Snapshot]] = {}
    for (media_buy_id, package_id), rows in grouped.items():
        available = [row for row in rows if row is not None]
        if len(available) == len(rows):
            result.setdefault(media_buy_id, {})[package_id] = _package_snapshot(available, observed_at)
    return result
