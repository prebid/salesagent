"""Sandbox controller scenarios on the two advertised transports."""

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from tests.bdd.steps._outcome_helpers import wire_field
from tests.bdd.steps.generic._dispatch import dispatch_request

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


@scenario(FEATURE, "Only the assigning sandbox account can read the verifier observation")
def test_provenance_audit():
    pass


@given("a sandbox placement with an advertised provenance audit query")
def audit_placement(ctx):
    from tests.harness.provenance_audit import setup_placement

    setup_placement(ctx["env"])
    ctx["account"] = {"sandbox": True, "account_id": "first"}
    invoke(ctx, "list_scenarios")
    assert "query_provenance_audit_observations" in wire_field(ctx, "scenarios")


def _assign_revision(ctx, oversight, evidence):
    from unittest.mock import patch

    from tests.bdd.steps.generic._dispatch import dispatch_via_client
    from tests.harness.provenance_audit import audit_creative

    with patch("src.compliance_testing.provenance.call_mcp_tool") as dial:
        dial.return_value.is_error = False
        dial.return_value.structured_content = evidence
        dispatch_via_client(
            ctx,
            "sync_creatives",
            {
                "account": {"account_id": "first"},
                "creatives": [audit_creative(oversight)],
                "assignments": [{"creative_id": "probe", "package_id": "placement"}],
                "idempotency_key": f"sandbox-provenance-assignment-{oversight}",
            },
        )
        assert not ctx["result"].is_error, ctx["result"]
        dial.assert_awaited_once()


@when("the buyer assigns a creative that claims a disclosure carveout")
def assign_creative(ctx):
    from tests.harness.provenance_audit import verifier_result

    _assign_revision(ctx, "edited", verifier_result("edited"))


@then("the Runner reads the verifier observation for that creative")
def read_observation(ctx):
    invoke(ctx, "query_provenance_audit_observations", creative_id="probe")
    assert wire_field(ctx, "success")
    assert wire_field(ctx, "audit_observations")[0]["code"] == "OVERSIGHT_DISCLOSURE_CARVEOUT_CLAIMED"


@then("another sandbox account receives NOT_FOUND for the same creative")
def other_account(ctx):
    original = ctx["account"]
    ctx["account"] = {"sandbox": True, "account_id": "other"}
    invoke(ctx, "query_provenance_audit_observations", creative_id="probe")
    assert wire_field(ctx, "error") == "NOT_FOUND"
    ctx["account"] = original


@when("the assigning buyer revises the creative and the verifier reports no observations")
def revise_creative(ctx):
    _assign_revision(ctx, "directed", {"results": [{"feature_id": "ai_generated", "value": False}]})


@then("the Runner sees no evidence from the earlier revision")
def read_revised_observation(ctx):
    invoke(ctx, "query_provenance_audit_observations", creative_id="probe")
    assert wire_field(ctx, "success")
    assert wire_field(ctx, "audit_observations") == []
