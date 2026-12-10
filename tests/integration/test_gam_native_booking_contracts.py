"""Native booking obligations formerly graded through replaced internal managers.

Only Google's SDK is replaced. These grade internal package/vendor ID correlation,
held line payloads and private partial-placement evidence. Seller approval/workflow
rows and buyer-facing refusal envelopes stay at the caller/BDD boundary.
"""

import pytest

from src.core.adapter_types import PartialPlacementFault, PlanRefusal
from src.core.exceptions import AdCPInternalError, AdCPRateLimitError
from tests.factories import ProductFactory, TenantFactory
from tests.harness.gam_native import NativeGamEnv
from tests.helpers.gam_client import gam_fault

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_native_plan_and_execute_preserve_every_requested_package_identity(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        first, second = env.display_buy(), env.display_buy()
        packages = (
            first.packages[0].model_copy(update={"package_id": "first-package"}),
            second.packages[0].model_copy(update={"package_id": "second-package"}),
        )
        buy = first.model_copy(update={"packages": packages, "total_budget": first.total_budget + second.total_budget})
        before = list(env.client.mock_calls)
        plan = env.adapter.plan(buy)
        assert not isinstance(plan, PlanRefusal), plan
        assert tuple(spec.package_id for spec in plan.line_items) == tuple(package.package_id for package in packages)
        assert env.client.mock_calls == before
        placed = env.adapter.execute(plan)
        assert placed.media_buy_id == buy.media_buy_id
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        assert placed.order_id == str(order["id"])
        held = env.client.created_objects[("LineItemService", "createLineItems")]
        assert placed.line_items == {row["externalId"]: (str(row["id"]),) for row in held}
        assert set(placed.line_items) == {"first-package", "second-package"}


@pytest.mark.parametrize("delivery_type,line_type", [("guaranteed", "STANDARD"), ("non_guaranteed", "PRICE_PRIORITY")])
def test_native_product_delivery_type_controls_default_cpm_booking(integration_db, delivery_type, line_type):
    with NativeGamEnv() as env:
        env.arrange()
        product = ProductFactory(
            tenant=TenantFactory(),
            delivery_type=delivery_type,
            implementation_config={
                "targeted_ad_unit_ids": ["4000001"],
                "creative_placeholders": [{"width": 300, "height": 250}],
            },
        )
        buy = env.buy_for_product(product)
        plan = env.adapter.plan(buy)
        assert not isinstance(plan, PlanRefusal), plan
        assert plan.line_items[0].line_item["lineItemType"] == line_type
        placed = env.adapter.execute(plan)
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert line["lineItemType"] == line_type
        assert placed.line_items == {buy.packages[0].package_id: (str(line["id"]),)}


def test_native_line_creation_refusal_retains_cause_and_observed_owned_cleanup(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        env.client.GetService("LineItemService").createLineItems.side_effect = gam_fault("ServerError.SERVER_ERROR")
        plan = env.adapter.plan(env.display_buy())
        with pytest.raises(AdCPInternalError) as refused:
            env.adapter.execute(plan)
        partial = refused.value.internal_detail
        assert isinstance(partial, PartialPlacementFault)
        assert "ServerError.SERVER_ERROR" in str(partial.__cause__)
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        assert order["isArchived"] is True
        assert partial.partial is not None
        assert partial.partial.order_id == str(order["id"])
        assert partial.compensated == (partial.partial,)
        assert partial.uncompensated == ()
        assert env.client.created_objects.get(("LineItemService", "createLineItems"), []) == []


def test_native_order_quota_keeps_actual_vendor_refusal_for_caller_classification(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        env.client.GetService("OrderService").createOrders.side_effect = gam_fault("QuotaError.EXCEEDED_QUOTA")
        plan = env.adapter.plan(env.display_buy())
        with pytest.raises(AdCPRateLimitError) as refused:
            env.adapter.execute(plan)
        partial = refused.value.internal_detail
        assert isinstance(partial, PartialPlacementFault)
        assert "QuotaError.EXCEEDED_QUOTA" in str(partial.__cause__)
        assert env.client.created_objects.get(("OrderService", "createOrders"), []) == []
        assert env.client.created_objects.get(("LineItemService", "createLineItems"), []) == []


@pytest.mark.parametrize(
    "configured,requested,expected",
    [
        ("AS_FAST_AS_POSSIBLE", None, "AS_FAST_AS_POSSIBLE"),
        ("AS_FAST_AS_POSSIBLE", "even", "EVENLY"),
        ("EVENLY", "asap", "AS_FAST_AS_POSSIBLE"),
        (None, None, "EVENLY"),
    ],
)
def test_native_pacing_preserves_absence_and_honors_explicit_preference(
    integration_db, configured, requested, expected
):
    from adcp.types.domains.enums.pacing import Pacing

    with NativeGamEnv() as env:
        env.arrange()
        buy = env.display_buy()
        package = buy.packages[0]
        config = package.product_config.model_copy(update={"delivery_rate_type": configured})
        package = package.model_copy(
            update={"product_config": config, "pacing": Pacing(requested) if requested else None}
        )
        plan = env.adapter.plan(buy.model_copy(update={"packages": (package,)}))
        assert not isinstance(plan, PlanRefusal), plan
        env.adapter.execute(plan)
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert line["deliveryRateType"] == expected
