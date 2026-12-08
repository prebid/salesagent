"""Pure delivery payload round-trip coverage.

Real caller-read and session contracts live in test_adapter_delivery_session_lifetime;
reachable future-flight and seed-precedence behavior runs through the BDD wire.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    DeliveryTotals,
    ReportingPeriod,
)


def _seeded_response(media_buy_id: str = "mb_seed") -> AdapterGetMediaBuyDeliveryResponse:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return AdapterGetMediaBuyDeliveryResponse(
        media_buy_id=media_buy_id,
        reporting_period=ReportingPeriod(start=start, end=start + timedelta(days=7)),
        totals=DeliveryTotals(impressions=5000, spend=50.0, clicks=25),
        by_package=[AdapterPackageDelivery(package_id="pkg_001", impressions=5000, spend=50.0)],
        currency="USD",
    )


class TestPayloadRoundtrip:
    def test_model_dump_json_then_validate_is_lossless(self):
        """The stored wire dump round-trips back into an identical response."""
        original = _seeded_response("mb_round")
        dumped = original.model_dump(mode="json")
        restored = AdapterGetMediaBuyDeliveryResponse.model_validate(dumped)

        assert restored.media_buy_id == original.media_buy_id
        assert restored.reporting_period.start == original.reporting_period.start
        assert restored.reporting_period.end == original.reporting_period.end
        assert restored.totals.impressions == original.totals.impressions
        assert restored.totals.spend == original.totals.spend
        assert restored.totals.clicks == original.totals.clicks
        assert restored.currency == original.currency
        assert [p.package_id for p in restored.by_package] == [p.package_id for p in original.by_package]
