"""Sandbox controller scenarios on the two advertised transports."""

import pytest
from pytest_bdd import given, parsers, scenario, then, when

pytestmark = [pytest.mark.requires_db, pytest.mark.usefixtures("installed_controller")]
FEATURE = "features/BR-UC-032-compliance-test-controller.feature"
CONTEXT = {"correlation_id": "opaque", "nested": {"case": "AsSent"}}


@scenario(FEATURE, "Production account rejected — seller verifies persisted record and returns FORBIDDEN")
def test_live():
    pass


@scenario(FEATURE, "Production account rejected even when caller omits the account declaration")
def test_undeclared():
    pass


@scenario(FEATURE, "Sandbox account accepted — gate passes, scenario handler dispatched")
def test_sandbox():
    pass


@scenario(FEATURE, "list_scenarios returns the seller's advertised scenario set")
def test_list():
    pass


@scenario(FEATURE, "seed_product pre-populates a product fixture with stable ID")
def test_seed():
    pass


@scenario(FEATURE, "UNKNOWN_SCENARIO — seller cannot decode the scenario string")
def test_unknown():
    pass


@given("the Runner has an authenticated connection to the Seller Agent")
def authenticated(ctx):
    assert ctx["env"].credential()


@given(parsers.parse('an account "{account_id}" exists in the seller\'s persisted records with sandbox flag {sandbox}'))
def grant(ctx, account_id, sandbox):
    from tests.factories.account import seed_default_account

    env = ctx["env"]
    env.setup_default_data(account_sandbox=True)
    seed_default_account(
        env._tenant_id,
        env._principal_id,
        account_id=account_id,
        natural_key=(env.CALLER_BRAND, env.CALLER_OPERATOR, sandbox == "true"),
    )
    ctx["account"] = {"sandbox": True, "account_id": account_id}
    env._commit_factory_data()
    ctx["before"] = env.accessible_account_ids()


@given("the Runner targets a sandbox-flagged account")
def target(ctx):
    from tests.factories.publisher import authorize_properties

    env = ctx["env"]
    tenant = env.setup_caller()
    authorize_properties(tenant, "outdoormagazine.example", [("outdoormagazine_example", ())])
    ctx["account"] = {"sandbox": True, "account_id": env.caller_account_id(True)}


def invoke(ctx, scenario, **params):
    payload = {"scenario": scenario, "context": CONTEXT}
    if ctx.get("account"):
        payload["account"] = ctx["account"]
    if params:
        payload["params"] = params
    result = ctx["env"].call_via(ctx["transport"], **payload)
    assert result.wire_response is not None, result.error
    ctx["response"] = result.wire_response


@when(parsers.re(r'the Runner invokes comply_test_controller with scenario "(?P<name>[^"]+)"(?P<suffix>.*)'))
def dispatch(ctx, name, suffix):
    if "omits the account" in suffix:
        ctx["account"] = None
    if name == "simulate_delivery":
        invoke(
            ctx,
            name,
            media_buy_id="mb-789",
            impressions=10000,
            clicks=150,
            reported_spend={"amount": 150, "currency": "USD"},
        )
    elif name == "seed_creative":
        invoke(
            ctx,
            name,
            creative_id="campaign_hero_video",
            fixture={
                "status": "approved",
                "format_id": {"id": "video_vast_30s", "agent_url": "https://creative.adcontextprotocol.org"},
                "assets": {
                    "vast_tag": {
                        "asset_type": "vast",
                        "delivery_type": "url",
                        "url": "https://buyer.example/creative.xml",
                    }
                },
            },
        )
    elif name == "seed_product":
        invoke(
            ctx,
            name,
            product_id="test-product",
            fixture={"name": "Display", "delivery_type": "non_guaranteed", "channels": ["display"]},
        )
    else:
        invoke(ctx, name)


@then(parsers.parse("the response has success {expected}"))
def success(ctx, expected):
    assert ctx["response"]["success"] is (expected == "true"), ctx["response"]


@then(parsers.parse('the response has error "{error}"'))
def refused(ctx, error):
    assert ctx["response"]["error"] == error


@then("the response has error_detail mentioning that the account is not a sandbox account")
@then("the seller verified the persisted record rather than trusting the caller's omitted declaration")
def sandbox_only(ctx):
    assert "sandbox" in ctx["response"]["error_detail"]


@then("the persisted state of the targeted entity is unchanged")
def unchanged(ctx):
    assert ctx["env"].accessible_account_ids() == ctx["before"]


@then("the sandbox-only gate passes")
@then("the response contains a scenarios array")
@then("each scenarios entry is a string from the documented scenario enum or a forward-compatible unknown string")
def scenarios(ctx):
    from src.compliance_testing import SCENARIOS

    assert ctx["response"]["scenarios"] == list(SCENARIOS)


@then("the request context is echoed unchanged in the response")
def echoed(ctx):
    assert ctx["response"]["context"] == CONTEXT


@then(parsers.parse('the product "{product_id}" is available for reference by ID in subsequent storyboard steps'))
def priced(ctx, product_id):
    assert ctx["response"]["success"]
    invoke(
        ctx,
        "seed_pricing_option",
        product_id=product_id,
        pricing_option_id="price",
        fixture={"pricing_model": "cpm", "currency": "USD", "floor_price": 22.0},
    )
    assert ctx["response"]["success"]
    assert ctx["env"].is_offered(product_id)
    from src.core.database.repositories.uow import ProductUoW

    with ProductUoW(ctx["env"]._tenant_id) as uow:
        assert not uow.list_offered([product_id], sandbox_principal_id="other_buyer")


@scenario(FEATURE, "A changed package context cannot replace a committed media buy")
def test_committed_package_context():
    pass


@when("the Runner seeds an active buy and tries to change its package context")
def seed_then_change(ctx):
    for ref in ("original", "changed"):
        invoke(
            ctx,
            "seed_media_buy",
            media_buy_id="mb-context",
            fixture={
                "status": "active",
                "currency": "USD",
                "total_budget": 5000,
                "packages": [{"package_id": "pkg", "budget": 5000, "context": {"buyer_ref": ref}}],
            },
        )
        if ref == "original":
            assert ctx["response"]["success"], ctx["response"]


@then("the changed seed is refused and the original package context is still visible to the buyer")
def read_package_context(ctx):
    from tests.harness.transport import Transport

    assert ctx["response"]["error"] == "INVALID_PARAMS", ctx["response"]
    for transport in (ctx["transport"], Transport.REST):
        result = ctx["client"].call(
            "get_media_buys",
            {"account": {"account_id": ctx["account"]["account_id"]}, "media_buy_ids": ["mb-context"]},
            transport,
        )
        assert result.wire_response, result.error
        (buy,) = result.wire_response["media_buys"]
        assert buy["media_buy_id"] == "mb-context"
        assert buy["confirmed_at"]
        (package,) = buy["packages"]
        assert package["context"] == {"buyer_ref": "original"}


@scenario(FEATURE, "seed_creative pre-populates an approved creative fixture")
def test_creative():
    pass


@then(parsers.parse('the creative "{creative_id}" is available for reference by ID'))
def approved_creative(ctx, creative_id):
    assert ctx["env"].creative_status(creative_id) == "approved"


@scenario(FEATURE, "simulate_delivery injects metrics and returns cumulative totals")
def test_simulation():
    pass


@given('a media buy "mb-789" exists in the sandbox')
def active_buy(ctx):
    invoke(
        ctx,
        "seed_media_buy",
        media_buy_id="mb-789",
        fixture={
            "status": "active",
            "currency": "USD",
            "total_budget": 5000,
            "packages": [{"package_id": "pkg", "budget": 5000}],
        },
    )
    assert ctx["response"]["success"], ctx["response"]


@then("the response has simulated with impressions 10000, clicks 150, reported_spend amount 150")
def amounts(ctx):
    simulated = ctx["response"]["simulated"]
    assert (simulated["impressions"], simulated["clicks"], simulated["reported_spend"]["amount"]) == (10000, 150, 150)


@then("the response has cumulative with running totals across all simulation calls for this media buy")
def cumulative(ctx):
    from tests.harness.transport import Transport

    totals = ctx["response"]["cumulative"]
    assert (totals["impressions"], totals["clicks"], totals["reported_spend"]["amount"]) == (10000, 150, 150)
    for transport in (ctx["transport"], Transport.REST):
        report = ctx["client"].call(
            "get_media_buy_delivery",
            {"media_buy_ids": ["mb-789"], "account": {"account_id": ctx["account"]["account_id"]}},
            transport,
        )
        assert report.wire_response, report.error
        buy = report.wire_response["media_buy_deliveries"][0]
        for row in (buy["totals"], buy["by_package"][0]):
            assert (row["impressions"], row["clicks"], row["spend"]) == (10000, 150, 150)
