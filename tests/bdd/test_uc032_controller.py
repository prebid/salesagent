"""Sandbox controller scenarios on the two advertised transports."""

import json
from urllib.parse import urlsplit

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
def dispatch(ctx, name, suffix, _pytest_bdd_example):
    if "omits the account" in suffix:
        ctx["account"] = None
    if name == "force_task_completion":
        if not suffix:
            return complete_boundary(ctx, _pytest_bdd_example["boundary"])
        assert f'task_id "{ctx["task_id"]}"' in suffix
        invoke(ctx, name, task_id=ctx["task_id"], result=ctx["completion_payload"])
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
    assert ctx["env"].is_offered(product_id)
    from src.core.database.repositories.uow import ProductUoW

    with ProductUoW(ctx["env"]._tenant_id) as uow:
        assert not uow.list_offered([product_id], sandbox_principal_id="other_buyer")


@scenario(FEATURE, "force_task_completion delivers result payload verbatim to push_notification_config.url")
def test_completion_webhook():
    pass


@scenario(
    FEATURE,
    "INVALID_PARAMS — force_task_completion result payload does not validate against async-response-data union branch",
)
def test_invalid_completion():
    pass


@given(parsers.parse('a task "{task_id}" is registered in state "submitted"'))
def pending_completion(ctx, task_id):
    ctx["task_id"] = task_id
    ctx["completion_payload"] = {
        "media_buy_id": "mb-async",
        "media_buy_status": "active",
        "confirmed_at": "2026-08-15T12:00:00Z",
        "revision": 1,
        "currency": "USD",
        "packages": [
            {
                "package_id": "pkg-1",
                "product_id": "prod-1",
                "budget": 30000,
                "pricing_option_id": "cpm",
                "paused": False,
            }
        ],
        "context": {"correlation_id": "buyerSupplied", "nested": {"retained": True}},
    }


@given(parsers.parse('the buyer has registered push_notification_config.url "{url}"'))
def register_receiver(ctx, url):
    # buyer.example stands for the local TLS buyer in this scenario.
    assert urlsplit(url).path == urlsplit(ctx["env"].webhook_url).path
    ctx["registered_url"] = url
    ctx["step_id"] = ctx["env"].open_registered_task(
        task_id=ctx["task_id"], media_buy_id=ctx["completion_payload"]["media_buy_id"]
    )


@given(parsers.parse('a task "{task_id}" is registered as a create_media_buy task'))
def invalid_payload(ctx, task_id):
    ctx["task_id"] = task_id
    ctx["step_id"] = ctx["env"].open_task(task_id=task_id)
    ctx["completion_payload"] = {"status": "completed", "products": [], "cache_scope": "account"}


@then('the task transitions to status "completed"')
def completed(ctx):
    assert ctx["env"].task_row(ctx["step_id"]) == ("completed", ctx["completion_payload"])


@then(parsers.parse('the seller delivers the result payload to "{url}"'))
def received(ctx, url):
    assert url == ctx["registered_url"]
    (request,) = ctx["env"].delivered_requests
    assert request.path == urlsplit(url).path
    ctx["delivered"] = json.loads(request.body)["result"]
    invoke(ctx, "force_task_completion", task_id=ctx["task_id"], result=ctx["completion_payload"])
    assert wire_field(ctx, "success")
    assert len(ctx["env"].delivered_requests) == 1


@then("the delivered payload preserves all caller-supplied fields verbatim")
@then("the seller MAY augment with seller-controlled fields like created_at or dsp_* IDs")
@then("the seller MUST NOT overwrite caller-supplied values")
def unchanged_payload(ctx):
    assert {key: ctx["delivered"][key] for key in ctx["completion_payload"]} == ctx["completion_payload"]


@then(
    "the response error_detail explains that the payload did not validate against the response branch for the task's original method"
)
def invalid_result_refused(ctx):
    assert "create_media_buy" in wire_field(ctx, "error_detail")
    assert ctx["env"].task_row(ctx["step_id"]) == ("pending", None)


@scenario(FEATURE, "BVA — params.result for force_task_completion (<boundary>)")
def test_result_boundary():
    pass


@scenario(FEATURE, "BVA — force_task_completion_verbatim_delivery (<boundary>)")
def test_delivery_boundary():
    pass


def complete_boundary(ctx, boundary):
    """Send each example over the controller transport and keep a row for the refusal checks."""
    env = ctx["env"]
    pending_completion(ctx, "task_boundary")
    sized = boundary.startswith("result payload size")
    if sized:
        # A2A represents numbers as doubles. Use a response without numeric fields
        # so re-encoding it in the dispatcher cannot add bytes at the limit.
        ctx["completion_payload"] = {"status": "completed", "products": [], "cache_scope": "account"}
    params = {"task_id": ctx["task_id"], "result": ctx["completion_payload"]}
    if boundary.startswith("force_task_completion succeeded") and "NOT registered" not in boundary:
        register_receiver(ctx, "https://buyer.example/webhook")
    else:
        ctx["step_id"] = env.open_task(
            task_id=ctx["task_id"], tool_name="get_products" if sized else "create_media_buy"
        )
    if sized:
        # Match the pinned controller SDK’s JSON encoding, including separator spaces.
        size = int(boundary.split()[4])
        result = params["result"]
        result["context"] = {"padding": ""}
        result["context"]["padding"] = "x" * (size - len(json.dumps(result).encode()))
        assert len(json.dumps(result).encode()) == size
    elif boundary.startswith("params."):
        del params[boundary.split()[0].removeprefix("params.")]
    elif boundary.startswith("result shape mismatches"):
        params["result"] = {"products": [], "cache_scope": "account", "status": "completed"}
    elif boundary.startswith("task_id refers"):
        params["task_id"] = "unknown"
    invoke(ctx, "force_task_completion", **params)


@then(parsers.parse('the params.result validation satisfies the boundary case "{boundary}"'))
def result_boundary(ctx, boundary):
    if boundary.startswith(("params.", "result shape", "task_id refers", "result payload size == 262145")):
        expected = "NOT_FOUND" if boundary.startswith("task_id") else "INVALID_PARAMS"
        assert wire_field(ctx, "error") == expected
        assert ctx["env"].task_row(ctx["step_id"]) == ("pending", None)
    else:
        assert wire_field(ctx, "success")
        assert ctx["env"].task_row(ctx["step_id"]) == ("completed", ctx["completion_payload"])


@then(parsers.parse('the verbatim-delivery contract satisfies the boundary case "{boundary}"'))
def delivery_boundary(ctx, boundary):
    assert wire_field(ctx, "success")
    assert ctx["env"].task_row(ctx["step_id"]) == ("completed", ctx["completion_payload"])
    if "NOT registered" in boundary:
        assert not ctx["env"].delivered_requests
        return
    # Every registered case must preserve all original keys, including nested values,
    # at the registered path. Extra seller keys are permitted only when disjoint.
    received(ctx, ctx["registered_url"])
    unchanged_payload(ctx)
