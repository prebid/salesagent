"""``simulate_delivery``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.compliance_testing.delivery import simulate_delivery
from src.compliance_testing.scenarios._base import ScenarioBase, required

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class DeliveryScenarios(ScenarioBase):
    async def simulate_delivery(  # noqa: PLR0913 - the SDK base signature, one keyword per wire field
        self,
        media_buy_id: str,
        impressions: int | None = None,
        clicks: int | None = None,
        plays: int | None = None,
        dooh_metrics: dict[str, Any] | None = None,
        conversions: int | None = None,
        delivery_date: str | None = None,
        conversion_value: float | None = None,
        commissionable_value: float | None = None,
        reported_spend: dict[str, Any] | None = None,
        reach: float | None = None,
        frequency: float | None = None,
        reach_unit: str | None = None,
        reach_window: dict[str, Any] | None = None,
        viewability: dict[str, Any] | None = None,
        vendor_metric_values: list[dict[str, Any]] | None = None,
        vendor_metric_values_by_package: dict[str, list[dict[str, Any]]] | None = None,
        not_yet_measurable_vendor_metrics: list[dict[str, Any]] | None = None,
        not_yet_measurable_vendor_metrics_by_package: dict[str, list[dict[str, Any]]] | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("simulate_delivery")
        params = {
            "impressions": impressions,
            "clicks": clicks,
            "plays": plays,
            "dooh_metrics": dooh_metrics,
            "conversions": conversions,
            "delivery_date": delivery_date,
            "conversion_value": conversion_value,
            "commissionable_value": commissionable_value,
            "reported_spend": reported_spend,
            "reach": reach,
            "frequency": frequency,
            "reach_unit": reach_unit,
            "reach_window": reach_window,
            "viewability": viewability,
            "vendor_metric_values": vendor_metric_values,
            "vendor_metric_values_by_package": vendor_metric_values_by_package,
            "not_yet_measurable_vendor_metrics": not_yet_measurable_vendor_metrics,
            "not_yet_measurable_vendor_metrics_by_package": not_yet_measurable_vendor_metrics_by_package,
        }
        return simulate_delivery(identity, required(media_buy_id, "media_buy_id"), params)
