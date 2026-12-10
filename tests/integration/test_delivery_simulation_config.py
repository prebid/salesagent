"""Integration coverage for server-side delivery seeding (#1418).

Real Postgres. Verifies (a) the repository get/upsert + tenant isolation, and
(b) the Mock adapter returns the seeded payload when a row exists for its
(tenant, media_buy). These exercise the same object the harness builds, so
in-process and e2e return byte-identical delivery numbers by construction.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_types import Placement
from src.core.database.repositories import DeliverySimulationConfigRepository
from src.core.schemas import Principal
from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    DeliveryTotals,
    ReportingPeriod,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _seeded_response(media_buy_id: str, impressions: int = 5000) -> AdapterGetMediaBuyDeliveryResponse:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return AdapterGetMediaBuyDeliveryResponse(
        media_buy_id=media_buy_id,
        reporting_period=ReportingPeriod(start=start, end=start + timedelta(days=7)),
        totals=DeliveryTotals(impressions=impressions, spend=impressions * 0.01, clicks=impressions / 200),
        by_package=[AdapterPackageDelivery(package_id="pkg_001", impressions=impressions, spend=impressions * 0.01)],
        currency="USD",
    )


class TestRepository:
    def test_upsert_then_get_roundtrips_payload(self, bound_factory_session):
        from tests.factories import TenantFactory

        tenant = TenantFactory()
        repo = DeliverySimulationConfigRepository(bound_factory_session, tenant.tenant_id)

        payload = _seeded_response("mb_repo").model_dump(mode="json")
        repo.upsert("mb_repo", payload)
        bound_factory_session.commit()

        row = repo.get("mb_repo")
        assert row is not None
        assert row.tenant_id == tenant.tenant_id
        assert row.media_buy_id == "mb_repo"
        assert row.response_payload == payload

    def test_upsert_updates_existing_row(self, bound_factory_session):
        from tests.factories import TenantFactory

        tenant = TenantFactory()
        repo = DeliverySimulationConfigRepository(bound_factory_session, tenant.tenant_id)

        first = repo.upsert("mb_update", _seeded_response("mb_update", impressions=1000).model_dump(mode="json"))
        bound_factory_session.commit()
        second = repo.upsert("mb_update", _seeded_response("mb_update", impressions=9000).model_dump(mode="json"))
        bound_factory_session.commit()

        # Same PK -> same row mutated, not a second insert.
        assert first is second
        assert repo.get("mb_update").response_payload["totals"]["impressions"] == 9000

    def test_tenant_isolation(self, bound_factory_session):
        """A row for tenant A is invisible to a repo scoped to tenant B."""
        from tests.factories import TenantFactory

        tenant_a = TenantFactory()
        tenant_b = TenantFactory()
        DeliverySimulationConfigRepository(bound_factory_session, tenant_a.tenant_id).upsert(
            "mb_shared", _seeded_response("mb_shared").model_dump(mode="json")
        )
        bound_factory_session.commit()

        assert (
            DeliverySimulationConfigRepository(bound_factory_session, tenant_a.tenant_id).get("mb_shared") is not None
        )
        assert DeliverySimulationConfigRepository(bound_factory_session, tenant_b.tenant_id).get("mb_shared") is None


class TestFactory:
    def test_factory_writes_row_consumable_by_repository(self, bound_factory_session):
        from tests.factories import DeliverySimulationConfigFactory, TenantFactory

        tenant = TenantFactory()
        payload = _seeded_response("mb_factory", impressions=7777).model_dump(mode="json")
        DeliverySimulationConfigFactory(
            tenant=tenant,
            media_buy_id="mb_factory",
            response_payload=payload,
        )
        bound_factory_session.commit()

        row = DeliverySimulationConfigRepository(bound_factory_session, tenant.tenant_id).get("mb_factory")
        assert row is not None
        assert row.response_payload["totals"]["impressions"] == 7777


@pytest.mark.parametrize("seeded", [True, False], ids=["seeded", "absent"])
def test_adapter_reports_the_callers_simulation_values(bound_factory_session, seeded):
    from tests.factories import DeliverySimulationConfigFactory, TenantFactory

    tenant = TenantFactory()
    response = _seeded_response("mb_adapter", impressions=12345)
    if seeded:
        DeliverySimulationConfigFactory(
            tenant=tenant, media_buy_id=response.media_buy_id, response_payload=response.model_dump(mode="json")
        )
    reports = DeliverySimulationConfigRepository(bound_factory_session, tenant.tenant_id).reports_for(
        [response.media_buy_id]
    )
    adapter = MockAdServer(
        {},
        Principal(principal_id="buyer", name="Buyer", platform_mappings={"mock": {"advertiser_id": "abc"}}),
        tenant_id=tenant.tenant_id,
        order_name_template=None,
        tenant_ai_config=None,
        simulation_source=reports.get,
    )
    adapter.connection_id = "mock-connection"
    placed = Placement(
        connection_id=adapter.connection_id,
        media_buy_id=response.media_buy_id,
        advertiser_id="abc",
        order_id="order",
        line_items={"pkg_001": ("line",)},
    )
    result = adapter.report(placed, response.reporting_period)
    expected = 12345 if seeded else 0
    assert (result.totals.impressions, result.rows["line"].metrics.impressions) == (expected, expected)
    assert result.totals.spend == expected * 0.01
    assert result.currency == response.currency
