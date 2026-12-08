"""Unit coverage for the Mock adapter's server-side delivery seeding (#1418).

The caller reads a per-(tenant, media_buy) row and supplies its detached value.
The adapter returns it verbatim; absent a value its existing fallback is unchanged.
The PostgreSQL caller-read and session lifetime contracts are integration-tested.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import factory

from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_delivery import MediaBuyDeliveryInputs
from src.core.schemas import Principal
from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    DeliveryTotals,
    ReportingPeriod,
)


def _principal() -> Principal:
    return Principal(
        principal_id="principal_test",
        name="Test Principal",
        platform_mappings={},
    )


def _adapter(tenant_id: str | None = "tenant_test") -> MockAdServer:
    return MockAdServer(
        config={}, principal=_principal(), tenant_id=tenant_id, order_name_template=None, tenant_ai_config=None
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


class TestDeliverySimulationRead:
    def test_row_present_returns_seeded_response_exactly(self):
        """The caller's seeded value short-circuits the in-memory simulation."""
        adapter = _adapter()
        seeded = _seeded_response("mb_seed")
        inputs = MediaBuyDeliveryInputs(currency="USD", package_line_item_ids=(), simulated_response=seeded)
        with patch("src.core.database.database_session.get_db_session") as get_session:
            today = datetime(2026, 1, 5, tzinfo=UTC)
            result = adapter.get_media_buy_delivery(
                "mb_seed",
                ReportingPeriod(start=datetime(2026, 1, 1, tzinfo=UTC), end=today),
                today,
                delivery_inputs=inputs,
            )
            get_session.assert_not_called()
        assert result == seeded
        assert result.media_buy_id == "mb_seed"
        assert result.totals.impressions == 5000
        assert result.totals.spend == 50.0
        assert result.currency == "USD"
        assert len(result.by_package) == 1
        assert result.by_package[0].package_id == "pkg_001"
        assert result.by_package[0].impressions == 5000

    def test_row_absent_falls_through_to_legacy_behavior(self):
        """No supplied seed keeps the existing random fallback and empty packages."""
        adapter = _adapter()
        with patch("src.core.database.database_session.get_db_session") as get_session:
            today = datetime(2026, 1, 5, tzinfo=UTC)
            result = adapter.get_media_buy_delivery(
                "mb_unseeded",
                ReportingPeriod(start=datetime(2026, 1, 1, tzinfo=UTC), end=today),
                today,
                delivery_inputs=None,
            )
            get_session.assert_not_called()
        assert result.media_buy_id == "mb_unseeded"
        assert result.by_package == []
        assert result.totals.impressions >= 0

    def test_no_seed_preserves_existing_in_memory_campaign(self):
        """A stored future campaign returns zero rather than random missing-buy fill."""
        adapter = _adapter()
        today = datetime(2026, 1, 5, tzinfo=UTC)
        adapter._media_buys["mb_memory"] = factory.DictFactory.build(
            total_budget=120.0,
            start_time=today + timedelta(days=1),
            end_time=today + timedelta(days=8),
            packages=[],
        )
        with patch("src.core.database.database_session.get_db_session") as get_session:
            result = adapter.get_media_buy_delivery(
                "mb_memory",
                ReportingPeriod(start=datetime(2026, 1, 1, tzinfo=UTC), end=today),
                today,
                delivery_inputs=None,
            )
            get_session.assert_not_called()
        assert result.media_buy_id == "mb_memory"
        assert (result.totals.impressions, result.totals.spend, result.by_package) == (0, 0, [])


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
