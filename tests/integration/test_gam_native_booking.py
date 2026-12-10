"""Internal native planning/execution receipts and SOAP-held state (#2682).

These contracts observe vendor IDs, payloads and private transaction ownership,
which have no buyer wire field; public admission errors remain BDD obligations.
Only Google's SOAP service is replaced, and stored inputs use real factories.
"""

import pytest

from src.adapters.gam.buy_plan import GAMBuyPlan, plan_gam_buy
from src.adapters.gam.managers.targeting import GAMTargetingManager
from src.core.adapter_transaction import vendor_transaction
from src.core.adapter_types import Placement, PlanRefusal
from tests.harness.gam_native import NativeGamEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_detached_gam_plan_needs_no_credentials_or_vendor_call(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        buy = env.display_buy()
        before = list(env.client.mock_calls)
        targeting = GAMTargetingManager("detached", gam_client=None, targeting_config={})
        plan = plan_gam_buy(buy, env.adapter._rfc_connection, targeting)
        assert isinstance(plan, GAMBuyPlan), plan
        assert env.client.mock_calls == before
        assert plan.order["traffickerId"] == 2000001


def test_native_booking_retry_returns_same_observed_ids_without_another_create(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        plan = env.adapter.plan(env.display_buy())
        first = env.adapter.execute(plan)
        assert isinstance(first, Placement)
        assert env.adapter.execute(plan) == first
        assert len(env.client.created_objects[("OrderService", "createOrders")]) == 1
        assert len(env.client.created_objects[("LineItemService", "createLineItems")]) == 1


def test_native_booking_hands_owned_cleanup_to_seller_transaction(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        plan = env.adapter.plan(env.display_buy())
        with pytest.raises(RuntimeError, match="seller persistence refused"):
            with vendor_transaction():
                env.adapter.execute(plan)
                raise RuntimeError("seller persistence refused")
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert order["isArchived"] is True
        assert line["isArchived"] is True


def test_unavailable_native_snapshot_is_explicit_null(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy()))
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        line["stats"] = None
        assert env.adapter.snapshot([placed]).rows == {str(line["id"]): None}


def test_ready_native_snapshot_has_not_started_delivering_and_excludes_unowned_rows(integration_db):
    from src.core.schemas import DeliveryStatus
    from tests.helpers.gam_client import SoapObject

    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy()))
        rows = env.client.created_objects[("LineItemService", "createLineItems")]
        [line] = rows
        line["status"] = "READY"
        line["stats"] = {"impressionsDelivered": 0, "clicksDelivered": 0}
        rows.append(SoapObject(id=999, orderId=int(placed.order_id), stats={"impressionsDelivered": 99}))
        snapshot = env.adapter.snapshot([placed])
        assert set(snapshot.rows) == {str(line["id"])}
        assert snapshot.rows[str(line["id"])].delivery_status == DeliveryStatus.not_delivering


@pytest.mark.parametrize("missing", ["network_code", "network_time_zone", "trafficker_id", "network_currency_code"])
def test_missing_detached_connection_fact_refuses_before_any_vendor_call(integration_db, missing):
    with NativeGamEnv() as env:
        env.arrange()
        buy = env.display_buy()
        connection = env.adapter._rfc_connection.model_copy(update={missing: None})
        before = list(env.client.mock_calls)
        plan = plan_gam_buy(buy, connection, env.adapter.targeting_manager)
        assert isinstance(plan, PlanRefusal), plan
        assert [(problem.code, problem.field) for problem in plan.problems] == [("CONFIGURATION_ERROR", missing)]
        assert env.client.mock_calls == before


def test_missing_product_inventory_refuses_before_creating_an_order(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        buy = env.display_buy()
        package = buy.packages[0]
        empty = package.product_config.model_copy(update={"targeted_ad_unit_ids": [], "targeted_placement_ids": []})
        buy = buy.model_copy(update={"packages": (package.model_copy(update={"product_config": empty}),)})
        before = list(env.client.mock_calls)
        plan = env.adapter.plan(buy)
        assert isinstance(plan, PlanRefusal), plan
        assert [problem.code for problem in plan.problems] == ["PRODUCT_UNAVAILABLE"]
        assert env.client.mock_calls == before


@pytest.mark.parametrize("currency", ["USD", "EUR", "GBP", "JPY", "CAD"])
def test_booking_sends_the_agreed_currency_to_gam(integration_db, currency):
    with NativeGamEnv() as env:
        env.arrange(secondary_currencies=() if currency == "USD" else (currency,))
        buy = env.display_buy(currency=currency)
        plan = env.adapter.plan(buy)
        assert isinstance(plan, GAMBuyPlan), plan
        placed = env.adapter.execute(plan)
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert placed.order_id == str(order["id"])
        assert line["costPerUnit"] == {"currencyCode": currency, "microAmount": 5_000_000}


def test_planning_refuses_currency_outside_the_networks_primary_and_secondary_currencies(integration_db):
    with NativeGamEnv() as env:
        env.arrange(secondary_currencies=("EUR", "GBP"))
        plan = env.adapter.plan(env.display_buy(currency="JPY"))
        assert isinstance(plan, PlanRefusal), plan
        [problem] = plan.problems
        assert (problem.code, problem.field, problem.rejected_value) == ("UNSUPPORTED_FEATURE", "currency", "JPY")
        assert set(problem.accepted_values) == {"USD", "EUR", "GBP"}
        assert not env.client.created_objects.get(("OrderService", "createOrders"))
