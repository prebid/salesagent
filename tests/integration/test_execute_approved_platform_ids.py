"""Manual approval records the vendor order and membership of every package (#1037, #1506)."""

import pytest

from src.adapters.mock_ad_server import MockProductConfig
from src.core.database.repositories.creative import CreativeRepository
from src.core.database.repositories.placement import PlacementRepository
from src.core.tools.media_buy_create import ApprovalOutcome
from tests.factories import CreativeFactory
from tests.factories.media_buy import FIXTURE_PRODUCT_ID
from tests.harness.transport import Transport
from tests.helpers.media_buy_approval import booking_controller_env, uploadable_creative

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("count", (1, 2))
def test_approval_persists_all_vendor_line_items(integration_db, count):
    with booking_controller_env(auto_create=False, package_count=count, forecast_pending=False) as (
        env,
        tenant,
        _,
        payload,
    ):
        submitted = env.call_via(Transport.REST, **payload)
        assert not submitted.is_error, submitted.wire_error_envelope
        [buy] = env.media_buys_awaiting_approval()
        result = env.approve_pending_media_buy()
        assert result.outcome is ApprovalOutcome.EXECUTED, result.error
        [order] = env.gam_objects_created("OrderService", "createOrders")
        lines = env.gam_objects_created("LineItemService", "createLineItems")
        assert len(lines) == count
        repo = PlacementRepository(env.get_session(), tenant)
        [placed] = repo.list_for_buy(buy.media_buy_id)
        assert placed.order_id == str(order["id"])
        assert placed.line_items == {line["externalId"]: (str(line["id"]),) for line in lines}


def test_manual_approval_enriches_concept_and_is_filterable(integration_db):
    with booking_controller_env(auto_create=False, forecast_pending=False) as (env, tenant_id, _, payload):
        tenant, principal = env.setup_default_data()
        creative = uploadable_creative(CreativeFactory, tenant=tenant, principal=principal, status="approved")
        payload["packages"][0]["creative_assignments"] = [{"creative_id": creative.creative_id}]
        submitted = env.call_via(Transport.REST, **payload)
        assert not submitted.is_error, submitted.wire_error_envelope
        result = env.approve_pending_media_buy()
        assert result.outcome is ApprovalOutcome.EXECUTED, result.error

        [order] = env.gam_objects_created("OrderService", "createOrders")
        [owned] = env.gam_objects_created("CreativeService", "createCreatives")
        env.get_session().expire_all()
        concept = f"gam-order-{order['id']}"
        assert creative.data["concept_id"] == concept
        assert creative.data["concept_name"] == f"GAM Order {order['id']}"
        assert creative.data["concept_source"] == "gam_order"
        assert creative.data["ad_server_creative_id"] == str(owned["id"])
        assert creative.data["assets"]
        matched = CreativeRepository(env.get_session(), tenant_id).get_by_principal(
            principal.principal_id, concept_ids=[concept]
        )
        assert creative.creative_id in {row.creative_id for row in matched.creatives}


@pytest.mark.parametrize("returned_package", [None, "foreign-package", "buyer-package"])
def test_adapters_record_order_only_bookings_with_explicit_package_ownership(integration_db, returned_package):
    """An order-only receipt names its package even when the vendor has no line item IDs."""
    from unittest.mock import Mock

    from src.core.adapter_types import Placement, Plan
    from src.core.exceptions import AdCPPersistedStateError
    from src.core.tools._adapter_booking import execute_bookings
    from tests.factories import AdapterConfigFactory, MediaBuyFactory, PrincipalFactory, TenantFactory
    from tests.harness._base import BareIntegrationEnv

    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        connection = AdapterConfigFactory(tenant=tenant)
        buy = MediaBuyFactory(tenant=tenant)
        [purchase] = buy.packages
        package_id = purchase.package_id
        booked_version_id = purchase.booked_version_id
        assert booked_version_id > 0
        owner = connection.connection_id
        supplied = package_id if returned_package == "buyer-package" else returned_package
        placed = Placement(
            media_buy_id=buy.media_buy_id,
            connection_id=owner,
            order_id="order-only",
            advertiser_id="advertiser",
            line_items={supplied: ()} if supplied else {},
        )
        adapter = Mock()
        adapter.execute.return_value = placed
        repository = PlacementRepository(env.get_session(), tenant.tenant_id)
        receipts = []

        def execute():
            execute_bookings(
                repository,
                {owner: adapter},
                {owner: Plan()},
                receipts,
                identity=PrincipalFactory.make_identity(tenant_id=tenant.tenant_id, principal_id=buy.principal_id),
                media_buy_id=buy.media_buy_id,
                package_owners={package_id: owner},
            )

        if supplied != package_id:
            with pytest.raises(AdCPPersistedStateError):
                execute()
            assert repository.list_for_buy(buy.media_buy_id) == []
        else:
            execute()
            expected = Placement(
                media_buy_id=buy.media_buy_id,
                connection_id=owner,
                order_id="order-only",
                advertiser_id="advertiser",
                line_items={package_id: ()},
                product_configs={package_id: MockProductConfig()},
            )
            assert repository.list_for_buy(buy.media_buy_id) == [expected]
        assert receipts == [placed]
        assert (purchase.booked_version_id, purchase.booked_version.product_id) == (
            booked_version_id,
            FIXTURE_PRODUCT_ID,
        )
        assert set(purchase.booked_version.terms.connections) == {owner}
        terms = purchase.booked_version.terms.connections[owner]
        assert (terms.adapter_key, terms.document["daily_impressions"]) == ("mock", 10000)
