"""A GAM product's custom targeting reaches the line item in the shape GAM accepts (#1034).

``implementation_config.custom_targeting_keys`` is internal and never crosses the AdCP wire,
so no BDD scenario or storyboard can see what a valid one books: the only observable is what
the adapter sends GAM. (The refusal of one GAM cannot take does reach the buyer, and
``tests/bdd/features/local-gam-seller.feature`` grades it on the wire.) These tests drive the real adapter against a real database, with only the GAM client
stood in, and read ``customTargeting`` off the line item handed to ``createLineItems``.

GAM allows a custom targeting tree three levels deep, with an OR at the top: an OR set of
AND sets of ``CustomCriteria`` (API v202608, ``LineItemService.Targeting.customTargeting``).
Buyer and product targeting are read into one model of that shape (``CustomTargeting``),
ANDed there, and rendered once.
"""

import pytest
from pydantic import ValidationError

from src.core.adapter_types import PlanRefusal
from src.core.exceptions import AdCPAdapterError
from src.core.schemas import Targeting
from tests.factories import ProductFactory, TenantFactory
from tests.harness.gam_native import NativeGamEnv
from tests.helpers.gam_client import gam_criteria_set, gam_criterion

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: What the admin targeting widget saves: OR'd groups of AND'd criteria, GAM ids throughout.
WIDGET_GROUPS = {
    "groups": [
        {
            "criteria": [
                {"keyId": "11001", "values": ["448512", "448513"]},
                {"keyId": "11002", "values": ["448601"], "exclude": True},
            ]
        },
        {"criteria": [{"keyId": "11003", "values": ["448701"]}]},
    ]
}

#: Values the stand-in GAM holds by name, for the paths that resolve names to ids.
SPORTS, PREMIUM = 448001, 557002
GAM_VALUES = {(11001, "sports"): SPORTS, (22002, "premium"): PREMIUM}


@pytest.fixture
def native_env(integration_db):
    with NativeGamEnv() as env:
        env.arrange(custom_targeting_values=GAM_VALUES)
        yield env


def _create_media_buy(env, custom_targeting_keys: dict, targeting_overlay: Targeting | None = None):
    """The actual native plan/execute path for a factory-built stored product document."""
    product = ProductFactory(
        tenant=TenantFactory(),
        delivery_type="non_guaranteed",
        implementation_config={
            "targeted_ad_unit_ids": ["23312403859"],
            "creative_placeholders": [{"width": 300, "height": 250}],
            "custom_targeting_keys": custom_targeting_keys,
        },
    )
    buy = env.buy_for_product(product, targeting_overlay=targeting_overlay)
    plan = env.adapter.plan(buy)
    return plan if isinstance(plan, PlanRefusal) else env.adapter.execute(plan)


def _custom_targeting_sent_to_gam(env, custom_targeting_keys: dict, targeting_overlay: Targeting | None = None):
    placed = _create_media_buy(env, custom_targeting_keys, targeting_overlay)
    assert not isinstance(placed, PlanRefusal), placed
    [line_item] = env.client.created_objects[("LineItemService", "createLineItems")]
    return line_item["targeting"]["customTargeting"]


def test_widget_groups_on_a_product_reach_gam_as_criteria_sets(native_env):
    """The groups format the admin widget saves used to reach GAM as a raw "groups" field."""
    sent = _custom_targeting_sent_to_gam(native_env, WIDGET_GROUPS)

    assert sent == gam_criteria_set(
        "OR",
        [
            gam_criteria_set("AND", [gam_criterion(11001, [448512, 448513]), gam_criterion(11002, [448601], "IS_NOT")]),
            gam_criteria_set("AND", [gam_criterion(11003, [448701])]),
        ],
    )


def test_legacy_key_value_on_a_product_resolves_the_value_name(native_env):
    """A legacy ``{key_id: value_name}`` product config is resolved to GAM value ids.

    The builder makes a bare AND set of it; GAM takes only an OR at the top, so it is sent
    as an OR holding that one AND set.
    """
    sent = _custom_targeting_sent_to_gam(native_env, {"11001": "sports"})

    assert sent == gam_criteria_set("OR", [gam_criteria_set("AND", [gam_criterion(11001, [SPORTS])])])


def test_buyer_and_product_targeting_are_both_required(native_env):
    """Buyer AND product targeting, distributed over the product's OR'd groups.

    Wrapping the two trees in one AND set would put an AND above an OR, which GAM refuses,
    so ``buyer AND (group1 OR group2)`` reaches GAM as ``(buyer AND group1) OR (buyer AND group2)``.
    """
    buyer_overlay = Targeting(custom={"gam": {"key_values": {"22002": "premium"}}})

    sent = _custom_targeting_sent_to_gam(native_env, WIDGET_GROUPS, targeting_overlay=buyer_overlay)

    buyer = gam_criterion(22002, [PREMIUM])
    assert sent == gam_criteria_set(
        "OR",
        [
            gam_criteria_set(
                "AND", [buyer, gam_criterion(11001, [448512, 448513]), gam_criterion(11002, [448601], "IS_NOT")]
            ),
            gam_criteria_set("AND", [buyer, gam_criterion(11003, [448701])]),
        ],
    )


def test_targeting_gam_refuses_leaves_no_order_behind(native_env):
    """Package targeting is built before the order, so a refused value creates no empty order."""

    with pytest.raises(AdCPAdapterError):
        _create_media_buy(native_env, {"11001": "a value GAM does not hold"})

    assert native_env.client.GetService("OrderService").createOrders.call_args_list == []


def test_a_buyer_key_that_is_not_a_gam_key_id_is_the_buyers_to_correct(native_env):
    """Buyer key-values are read into the same model, so a key GAM cannot take is refused before any order."""
    buyer_overlay = Targeting(custom={"gam": {"key_values": {"sport": "football"}}})

    refused = _create_media_buy(native_env, WIDGET_GROUPS, targeting_overlay=buyer_overlay)
    assert isinstance(refused, PlanRefusal)
    assert [(problem.code, problem.field) for problem in refused.problems] == [("VALIDATION_ERROR", "custom")]

    assert native_env.client.GetService("OrderService").createOrders.call_args_list == []


def test_a_name_and_the_id_it_resolves_to_reach_gam_once(native_env):
    """A converted legacy name can sit beside the ID the widget picks for it; GAM gets the ID once."""
    sent = _custom_targeting_sent_to_gam(
        native_env, {"groups": [{"criteria": [{"keyId": "11001", "values": [{"name": "sports"}, str(SPORTS)]}]}]}
    )

    assert sent == gam_criteria_set("OR", [gam_criteria_set("AND", [gam_criterion(11001, [SPORTS])])])


def test_a_product_config_gam_cannot_take_is_the_sellers_to_fix(native_env):
    """The seller's configuration, so CONFIGURATION_ERROR naming the field: refused before any GAM call.

    A legacy key saved beside the groups is what the old blueprint merge produced.
    """
    merged = WIDGET_GROUPS | {"22002": "premium"}
    buyer_overlay = Targeting(custom={"gam": {"key_values": {"22002": "premium"}}})

    with pytest.raises(ValidationError) as exc_info:
        _create_media_buy(native_env, merged, targeting_overlay=buyer_overlay)

    assert exc_info.value.errors()[0]["loc"] == ("custom_targeting_keys", "22002")
    custom_targeting_service = native_env.client.GetService("CustomTargetingService")
    assert custom_targeting_service.getCustomTargetingValuesByStatement.call_args_list == []
    assert native_env.client.GetService("OrderService").createOrders.call_args_list == []
