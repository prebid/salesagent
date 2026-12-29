"""Fold mock delivery batches in receipt order for both the writer and the ad server."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    AdapterReportingPeriod,
    DeliveryTotals,
    ReportingPeriod,
)

COUNTERS = ("impressions", "clicks", "conversions", "plays")
AMOUNTS = ("conversion_value", "commissionable_value")
LATEST = ("reach", "frequency", "reach_unit", "reach_window", "viewability", "dooh_metrics")
SINGLE_PACKAGE = ("viewability", "plays", "dooh_metrics")


def _included(batch: dict[str, Any], period: ReportingPeriod | None) -> bool:
    if not batch.get("delivery_date") or period is None:
        return True
    day = date.fromisoformat(batch["delivery_date"])
    if isinstance(period, AdapterReportingPeriod):
        start, end = period.requested_start, period.requested_end
    else:
        start, end = period.start.date(), period.end.date()
    return (start is None or start <= day) and (end is None or day < end)


def _split(value: int, parts: int, index: int) -> int:
    share, remainder = divmod(value, parts)
    return share + (remainder if index == 0 else 0)


def _package(metrics: dict[str, Any], parts: int, index: int) -> dict[str, Any]:
    if parts == 1:
        return metrics
    result: dict[str, Any] = {key: _split(metrics[key], parts, index) for key in COUNTERS if key in metrics}
    for name in (*AMOUNTS, "spend"):
        if name in metrics:
            amount = metrics[name]
            scale = max(2, -int(amount.as_tuple().exponent))
            units = _split(int(amount.scaleb(scale)), parts, index)
            result[name] = Decimal(units).scaleb(-scale)
    return result


def simulated_report(
    report: AdapterGetMediaBuyDeliveryResponse,
    batches: list[dict[str, Any]],
    period: ReportingPeriod | None = None,
) -> AdapterGetMediaBuyDeliveryResponse:
    """Sum dated batches inside the half-open interval and all undated batches."""
    totals: dict[str, Any] = {"impressions": 0, "spend": Decimal(0)}
    for batch in batches:
        if not _included(batch, period):
            continue
        for name in COUNTERS:
            if name in batch:
                totals[name] = totals.get(name, 0) + batch[name]
        for name in AMOUNTS:
            if name in batch:
                totals[name] = totals.get(name, Decimal(0)) + Decimal(str(batch[name]))
        totals["spend"] += Decimal(str(batch.get("reported_spend", {}).get("amount", 0)))
        totals.update({name: batch[name] for name in LATEST if name in batch})
    packages = [
        AdapterPackageDelivery.model_validate(
            {"package_id": pkg.package_id, **_package(totals, len(report.by_package), i)}
        )
        for i, pkg in enumerate(report.by_package)
    ]
    return report.model_copy(
        update={
            "totals": DeliveryTotals.model_validate(totals),
            "by_package": packages,
            "reporting_period": period or report.reporting_period,
        }
    )
