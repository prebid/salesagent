"""Sandbox controller scenarios on the two advertised transports."""

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from tests.bdd.steps._outcome_helpers import wire_field
from tests.bdd.steps.generic._dispatch import dispatch_request, gate_and_record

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
    dispatch_request(ctx, **payload)


@when(parsers.re(r'the Runner invokes comply_test_controller with scenario "(?P<name>[^"]+)"(?P<suffix>.*)'))
def dispatch(ctx, name, suffix):
    if "omits the account" in suffix:
        ctx["account"] = None
    if name == "seed_product":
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
    assert wire_field(ctx, "success") is (expected == "true")


@then(parsers.parse('the response has error "{error}"'))
def refused(ctx, error):
    assert wire_field(ctx, "error") == error


@then("the response has error_detail mentioning that the account is not a sandbox account")
@then("the seller verified the persisted record rather than trusting the caller's omitted declaration")
def sandbox_only(ctx):
    assert "sandbox" in wire_field(ctx, "error_detail")


@then("the persisted state of the targeted entity is unchanged")
def unchanged(ctx):
    assert ctx["env"].accessible_account_ids() == ctx["before"]


@then("the sandbox-only gate passes")
@then("the response contains a scenarios array")
@then("each scenarios entry is a string from the documented scenario enum or a forward-compatible unknown string")
def scenarios(ctx):
    from src.compliance_testing import SCENARIOS

    assert wire_field(ctx, "scenarios") == list(SCENARIOS)


@then("the request context is echoed unchanged in the response")
def echoed(ctx):
    assert wire_field(ctx, "context") == CONTEXT


@then(parsers.parse('the product "{product_id}" is available for reference by ID in subsequent storyboard steps'))
def priced(ctx, product_id):
    assert wire_field(ctx, "success")
    invoke(
        ctx,
        "seed_pricing_option",
        product_id=product_id,
        pricing_option_id="price",
        fixture={"pricing_model": "cpm", "currency": "USD", "floor_price": 22.0},
    )
    assert wire_field(ctx, "success")
    ctx["env"].assert_private_inventory(product_id)


@scenario(FEATURE, "A forced product brief stays within the sandbox account on replay")
def test_product_arms():
    pass


@when(parsers.parse('the controller forces the "{arm}" discovery response'))
def force_discovery(ctx, arm):
    from tests.harness.transport import Transport

    env = ctx["env"]
    env.setup_caller(sandbox=False)
    ctx["arm"] = arm
    ctx["reads"] = []
    for transport in (ctx["transport"], Transport.REST):
        key = f"task_{transport.value}"
        params = {"arm": arm}
        if arm == "submitted":
            params["task_id"] = key
        else:
            params["reason"] = "No matching inventory"
        invoke(ctx, "force_get_products_arm", **params)
        assert wire_field(ctx, "success")
        account = {"account_id": env.caller_account_id(True)}
        body = {
            "account": account,
            "brief": "Curate display inventory for a fall trail campaign.",
            "buying_mode": "brief",
            "idempotency_key": f"brief_{transport.value}_{arm}",
        }
        gate_and_record(body)
        first = ctx["client"].call("get_products", body, transport)
        assert first.wire_response, first.error
        ctx["reads"].append((transport, first.wire_response, body, key))


@then("the buyer sees the forced response and the sibling cannot poll it")
def check_discovery(ctx):
    for transport, first, body, key in ctx["reads"]:
        assert first["status"] == ctx["arm"], first
        if ctx["arm"] == "rejected":
            assert first["reason"] == "No matching inventory"
            continue
        assert first["task_id"] == key
        account = body["account"]
        poll_body = {"account": account, "task_id": key}
        gate_and_record(poll_body)
        poll = ctx["client"].call("get_task_status", poll_body, transport)
        assert poll.wire_response["status"] == "submitted", poll.wire_response
        list_body = {"account": account, "filters": {"task_ids": [key]}}
        gate_and_record(list_body)
        listing = ctx["client"].call("list_tasks", list_body, transport)
        assert [t["task_id"] for t in listing.wire_response["tasks"]] == [key]
        sibling = {"account_id": ctx["env"].caller_account_id(False)}
        sibling_body = {"account": sibling, "task_id": key}
        gate_and_record(sibling_body)
        refused = ctx["client"].call("get_task_status", sibling_body, transport)
        refused.assert_wire_error("REFERENCE_NOT_FOUND")
        gate_and_record(body)
        replay = ctx["client"].call("get_products", body, transport)
        assert replay.wire_response["task_id"] == key and replay.wire_response["replayed"] is True, replay.wire_response


@scenario(FEATURE, "An upstream outage marks only the next populated product response stale")
def test_stale_catalog():
    pass


@when("the Runner forces an outage before reading the product catalog twice")
def outage(ctx):
    from tests.harness.transport import Transport

    body = {
        "account": {"account_id": ctx["env"].caller_account_id(True)},
        "buying_mode": "wholesale",
        "filters": {"channels": ["display"]},
    }
    ctx["account"] = {"sandbox": True}
    ctx["pairs"] = []
    for transport in (ctx["transport"], Transport.REST):
        invoke(
            ctx,
            "force_upstream_unavailable",
            tool="get_products",
            upstream_name="inventory-service",
            cache_age_seconds=60,
        )
        assert wire_field(ctx, "success")
        pair = []
        for _ in range(2):
            gate_and_record(body)
            pair.append(ctx["client"].call("get_products", body, transport))
        ctx["pairs"].append(pair)


@then("only the first populated catalog has a stale response advisory")
def only_first_stale(ctx):
    for stale, fresh in ctx["pairs"]:
        for result in (stale, fresh):
            assert result.wire_response, result.error
            assert result.wire_response.get("products"), result.wire_response
        (advisory,) = [error for error in stale.wire_response["errors"] if error["code"] == "STALE_RESPONSE"]
        assert advisory["field"] == "products"
        details = advisory["details"]
        assert details["served_from_cache"] is True
        assert details["cache_age_seconds"] == 60
        assert details["upstream"]["name"] == "inventory-service"
        assert all(error["code"] != "STALE_RESPONSE" for error in fresh.wire_response.get("errors") or [])
