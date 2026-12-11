"""Correlate actual submitted handles with the registered task tools on every wire."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from pytest_bdd import given, parsers, scenarios, then, when

from src.core.database.models import Creative, MediaBuy, ObjectWorkflowMapping, WorkflowStep
from tests.bdd.steps._outcome_helpers import wire_dict
from tests.bdd.steps.generic._dispatch import dispatch_via_client
from tests.factories.mint import mint_id
from tests.factories.request import OMIT, CompleteTaskRequestFactory, UpdateMediaBuyRequestFactory
from tests.harness.transport import NO_IDENTITY_OVERRIDE, TransportResult

scenarios("features/local-uc002-task-review-status.feature")

_BUYER_QUESTION = "Please confirm whether the requested flight should include weekends."


@given("workflow status updates use the real persisted manager")
def real_workflow_updates(ctx: dict) -> None:
    ctx["env"].use_real_workflow_updates()


@given("the seller requires human review for media-buy updates")
def require_actual_update_review(ctx: dict) -> None:
    ctx["env"].require_update_review()


@then("the returned task is a persisted seller review without a committed-buy response")
def capture_actual_review_task(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["status"] == "submitted"
    assert not {"media_buy_id", "packages", "confirmed_at", "revision"} & body.keys()
    task_id = body["task_id"]
    assert isinstance(task_id, str) and task_id
    env = ctx["env"]
    step = env.get_one(WorkflowStep, step_id=task_id)
    assert step.status == "requires_approval"
    assert step.owner == "system"
    assert step.tool_name == "create_media_buy"
    mapping = env.get_one(ObjectWorkflowMapping, step_id=task_id, object_type="media_buy")
    buy = env.get_one(MediaBuy, tenant_id=env.tenant_id, media_buy_id=mapping.object_id)
    assert buy.principal_id == ctx["principal"].principal_id
    assert buy.account_id == ctx["request_kwargs"]["account"]["account_id"]
    ctx["review_task_id"] = task_id
    ctx["review_buy_id"] = buy.media_buy_id
    ctx["review_context_id"] = step.context_id
    ctx["review_created_at"] = step.created_at
    ctx["review_tool"] = "create_media_buy"
    if "task_a" in ctx:
        ctx["task_b"] = task_id
        ctx["account_b"] = deepcopy(ctx["request_kwargs"]["account"])


@when("the buyer submits a name change for the same actual buy")
def submit_actual_update(ctx: dict) -> None:
    _update_buy(
        ctx,
        ctx["review_buy_id"],
        ctx["request_kwargs"]["account"],
        "Buyer requested this revised campaign name",
    )


def _update_buy(ctx: dict, buy_id: str, account: dict, name: str) -> None:
    payload = UpdateMediaBuyRequestFactory.payload(media_buy_id=buy_id, account=account, name=name)
    ctx["last_update_request"] = deepcopy(payload)
    dispatch_via_client(
        ctx,
        "update_media_buy",
        payload,
        credential=ctx.get("credential_b", NO_IDENTITY_OVERRIDE),
    )


@then("the returned update task persists its submitted receipt despite its principal owner")
def capture_actual_update_review(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["status"] == "submitted"
    assert not {"media_buy_id", "packages", "confirmed_at", "revision"} & body.keys()
    env = ctx["env"]
    step = env.get_one(WorkflowStep, step_id=body["task_id"])
    assert (step.status, step.owner, step.tool_name) == ("requires_approval", "principal", "update_media_buy")
    assert step.response_data["status"] == "submitted"
    for key, value in ctx["last_update_request"].items():
        assert step.request_data[key] == value
    mapping = env.get_one(ObjectWorkflowMapping, step_id=step.step_id, object_type="media_buy")
    assert mapping.object_id == ctx["review_buy_id"]
    ctx["review_task_id"] = step.step_id
    ctx["review_context_id"] = step.context_id
    ctx["review_created_at"] = step.created_at
    ctx["review_tool"] = "update_media_buy"


def _prepare_task_caller(ctx: dict, scope: str) -> None:
    from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults, given_tenant_review_only

    env = ctx["env"]
    ctx["account_a"] = deepcopy(ctx["request_kwargs"]["account"])
    ctx["task_a"] = ctx["review_task_id"]
    ctx["buy_a"] = ctx["review_buy_id"]
    ctx["credential_a"] = env.credential()
    if "buyer_task_id" in ctx:
        ctx["caller_action_a"] = ctx["buyer_task_id"]
    original_tenant_id, original_principal_id = env.tenant_id, ctx["principal"].principal_id
    seeded = env.prepare_task_caller(scope, ctx["account_a"]["account_id"])
    ctx.update(tenant=seeded.tenant, principal=seeded.principal)
    if scope == "tenant":
        assert seeded.tenant.tenant_id != original_tenant_id
        assert seeded.principal.principal_id == original_principal_id
    elif scope == "principal":
        assert seeded.principal.principal_id != original_principal_id
    else:
        assert scope == "account"
        assert seeded.account_id != ctx["account_a"]["account_id"]
    if seeded.product_and_pricing is not None:
        ctx["default_product"], ctx["default_pricing_option"] = seeded.product_and_pricing
        del ctx["request_kwargs"]
        _ensure_request_defaults(ctx)
        given_tenant_review_only(ctx)
    payload = deepcopy(ctx["request_kwargs"])
    payload["account"] = {"account_id": seeded.account_id}
    payload["idempotency_key"] = mint_id("other-task-owner")
    ctx["request_kwargs"] = payload
    ctx["credential_b"] = seeded.credential


@given("the same principal may act on a distinct second account")
def prepare_second_account_caller(ctx: dict) -> None:
    _prepare_task_caller(ctx, "account")


@given(parsers.parse("another {scope} caller has its own authorized account"))
def prepare_other_task_caller(ctx: dict, scope: str) -> None:
    assert scope in {"principal", "tenant"}
    _prepare_task_caller(ctx, scope)


@when("the second caller submits a create request")
def second_caller_submits(ctx: dict) -> None:
    dispatch_via_client(ctx, "create_media_buy", ctx["request_kwargs"], credential=ctx["credential_b"])


@when("the buyer reconciles both actual task handles under account B")
@when("both callers reconcile their own tasks and the second caller probes the first")
def reconcile_two_accounts(ctx: dict) -> None:
    ctx["account_results"] = _query_account_tasks(
        ctx,
        (
            ("own_a", ctx["account_a"], ctx["task_a"], ctx["credential_a"]),
            ("own_b", ctx["account_b"], ctx["task_b"], ctx["credential_b"]),
            ("foreign", ctx["account_b"], ctx["task_a"], ctx["credential_b"]),
        ),
    )


def _query_account_tasks(ctx: dict, callers: tuple) -> dict:
    results = {}
    for label, account, task_id, credential in callers:
        results[(label, "requested_id")] = task_id
        for operation, tool, terms in (
            ("read", "get_task_status", {"task_id": task_id}),
            ("list", "list_tasks", {"filters": {"task_ids": [task_id]}}),
        ):
            dispatch_via_client(ctx, tool, {**terms, "account": account}, credential=credential)
            results[(label, operation)] = ctx["result"]
        if label == "foreign":
            absent_id = ctx["env"].absent_workflow_step_id()
            results[("absent_task", "requested_id")] = absent_id
            dispatch_via_client(
                ctx,
                "get_task_status",
                {"task_id": absent_id, "account": account},
                credential=credential,
            )
            results[("absent_task", "read")] = ctx["result"]
    return results


def _assert_account_task(results: dict, label: str, task_id: str) -> None:
    assert wire_dict({"result": results[(label, "read")]})["task_id"] == task_id
    body = wire_dict({"result": results[(label, "list")]})
    assert [task["task_id"] for task in body["tasks"]] == [task_id]
    assert body["query_summary"] == {"total_matching": 1, "returned": 1}
    for task in body["tasks"]:
        _assert_public_summary(task)


def _assert_public_summary(task: dict) -> None:
    assert not {"context_id", "tool_name", "owner", "associated_objects", "error_message", "summary"} & task.keys()


@then("both actual account tasks are readable under their own selected account")
def assert_both_account_tasks(ctx: dict) -> None:
    for label, task_id in (("own_a", ctx["task_a"]), ("own_b", ctx["task_b"])):
        _assert_account_task(ctx["account_results"], label, task_id)


@then(parsers.parse("account B cannot {operation} account A's task while both own-task controls succeed"))
@then(parsers.parse("the second caller cannot {operation} the first caller's task and both own-task controls succeed"))
def assert_two_account_isolation(ctx: dict, operation: str) -> None:
    results = ctx["account_results"]
    assert_both_account_tasks(ctx)
    _assert_unavailable_task(results, operation)


def _assert_unavailable_task(results: dict, operation: str) -> None:
    if operation == "read":
        envelopes = []
        for label in ("foreign", "absent_task"):
            result = results[(label, "read")]
            result.assert_wire_error("REFERENCE_NOT_FOUND", recovery="correctable")
            envelope = deepcopy(result.wire_error_object())
            assert envelope is not None
            assert envelope["details"]["step_id"] == results[(label, "requested_id")]
            # This one value is the identifier the buyer supplied, not a seller
            # disclosure. Every other envelope field must remain indistinguishable.
            envelope["details"]["step_id"] = "<echoed-task-id>"
            envelopes.append(envelope)
        assert envelopes[0] == envelopes[1]
    else:
        assert operation == "list"
        body = wire_dict({"result": results[("foreign", "list")]})
        assert body["tasks"] == []
        assert body["query_summary"] == {"total_matching": 0, "returned": 0}
        assert body["pagination"]["has_more"] is False


@given("a genuine buyer-action task for the same buy asks a useful question")
def buyer_action_control(ctx: dict) -> None:
    ctx["buyer_task_id"] = ctx["env"].seed_buyer_action_task(
        ctx["review_task_id"], ctx["review_buy_id"], _BUYER_QUESTION
    )


@when("the buyer polls and filters the returned review and buyer-action tasks")
def query_review_and_buyer_action(ctx: dict) -> None:
    ids = [ctx["review_task_id"], ctx["buyer_task_id"]]
    account = ctx["request_kwargs"]["account"]
    queries = {
        "review": ("get_task_status", {"task_id": ids[0]}),
        "buyer": ("get_task_status", {"task_id": ids[1]}),
        "submitted": ("list_tasks", {"filters": {"task_ids": ids, "status": "submitted"}}),
        "input-required": ("list_tasks", {"filters": {"task_ids": ids, "status": "input-required"}}),
        "asc": ("list_tasks", {"filters": {"task_ids": ids}, "sort": {"field": "status", "direction": "asc"}}),
        "desc": ("list_tasks", {"filters": {"task_ids": ids}, "sort": {"field": "status", "direction": "desc"}}),
        "unfinished": ("get_task_status", {"task_id": ids[0], "include_result": True, "include_history": True}),
    }
    results = {}
    for name, (tool, payload) in queries.items():
        dispatch_via_client(ctx, tool, {**payload, "account": account, "context": {"query": name}})
        results[name] = ctx["result"]
    ctx["task_query_results"] = results


@then("task reads filters and sorting distinguish seller review from buyer action")
def assert_review_and_buyer_action(ctx: dict) -> None:
    bodies = {name: wire_dict({"result": result}) for name, result in ctx["task_query_results"].items()}
    review, buyer = ctx["review_task_id"], ctx["buyer_task_id"]
    actual = {name: body["status"] for name, body in bodies.items() if name in {"review", "buyer"}}
    actual.update(
        {
            name: [task["task_id"] for task in bodies[name]["tasks"]]
            for name in ("submitted", "input-required", "asc", "desc")
        }
    )
    assert actual == {
        "review": "submitted",
        "buyer": "input-required",
        "submitted": [review],
        "input-required": [buyer],
        "asc": [buyer, review],
        "desc": [review, buyer],
    }
    assert bodies["buyer"]["message"] == _BUYER_QUESTION
    unfinished = bodies["unfinished"]
    assert "result" not in unfinished
    assert [entry["type"] for entry in unfinished["history"]] == ["request"]
    assert unfinished["history"][0]["data"]["account"] == ctx["request_kwargs"]["account"]
    assert datetime.fromisoformat(unfinished["history"][0]["timestamp"]) == ctx["review_created_at"]
    for name, body in bodies.items():
        assert body["context"] == {"query": name}
        if name == "unfinished":
            continue
        if name in {"review", "buyer"}:
            assert body["task_id"] == (review if name == "review" else buyer)
            assert body["context_id"] == ctx["review_context_id"]
            assert body["task_type"] == ctx["review_tool"]
            assert body["protocol"] == "media-buy"
            assert "history" not in body
        else:
            count = 1 if name in {"submitted", "input-required"} else 2
            assert body["query_summary"] == {"total_matching": count, "returned": count}
            assert body["pagination"]["has_more"] is False
            assert all(
                (task["task_type"], task["domain"], task["status"])
                == (ctx["review_tool"], "media-buy", {review: "submitted", buyer: "input-required"}[task["task_id"]])
                for task in body["tasks"]
            )
            for task in body["tasks"]:
                _assert_public_summary(task)


@when(parsers.parse("the buyer attempts to {operation} the task with account {form}"))
def reconcile_without_account(ctx: dict, operation: str, form: str) -> None:
    assert operation in {"read", "list"}
    assert form in {"omitted", "null"}
    task_id = ctx["review_task_id"]
    tool, payload = (
        ("get_task_status", {"task_id": task_id})
        if operation == "read"
        else ("list_tasks", {"filters": {"task_ids": [task_id]}})
    )
    if form == "null":
        payload["account"] = None
    dispatch_via_client(ctx, tool, payload)


@then("task reconciliation rejects the missing account before disclosing the task")
def assert_missing_reconciliation_account(ctx: dict) -> None:
    ctx["result"].assert_wire_error("INVALID_REQUEST", recovery="correctable", field="account")


@when(parsers.parse("the buyer attempts to complete the caller-action task with account {form}"))
def complete_without_account(ctx: dict, form: str) -> None:
    assert form in {"omitted", "null"}
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["buyer_task_id"])
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["buyer_task_id"], account=OMIT if form == "omitted" else None),
    )


@then("task completion rejects the missing account without changing the caller-action task")
def assert_missing_completion_account(ctx: dict) -> None:
    assert ctx["env"].task_state(ctx["buyer_task_id"]) == ctx["protected_task_before"]
    ctx["result"].assert_wire_error("INVALID_REQUEST", recovery="correctable", field="account")


@when("the buyer completes the genuine caller-action task")
def complete_caller_action(ctx: dict) -> None:
    # AFTER contract epoch: required account is now advertised. The preserved
    # 0584/030 BEFORE bodies omitted it; this is deliberately a different body.
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["buyer_task_id"], account=ctx["request_kwargs"]["account"]),
        credential=ctx.get("credential_b", NO_IDENTITY_OVERRIDE),
    )


@then("the actual caller-action task is completed")
def assert_caller_action_completed(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert (body["task_id"], body["status"]) == (ctx["buyer_task_id"], "completed")
    state = ctx["env"].task_state(ctx["buyer_task_id"])
    assert state["status"] == "completed"
    assert state["response_data"] == {"manually_completed": True, "completed_by": ctx["principal"].principal_id}
    assert datetime.fromisoformat(body["completed_at"]) == state["completed_at"]


@when("the buyer attempts to complete the internal seller-review task")
def complete_internal_review(ctx: dict) -> None:
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["review_task_id"])
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["review_task_id"], account=ctx["request_kwargs"]["account"]),
    )


@then("internal seller review rejects caller completion without changing its state")
def assert_internal_review_not_writable(ctx: dict) -> None:
    assert ctx["env"].task_state(ctx["review_task_id"]) == ctx["protected_task_before"]
    ctx["result"].assert_wire_error("REFERENCE_NOT_FOUND", recovery="correctable")


@given("account A access is revoked while account B access remains")
def revoke_account_a(ctx: dict) -> None:
    ctx["env"].revoke_task_account(ctx["account_a"]["account_id"], ctx["account_b"]["account_id"])


@when("the buyer probes the revoked account and its retained account")
def probe_revoked_account(ctx: dict) -> None:
    absent = {"account_id": ctx["env"].absent_task_account_id()}
    ctx["revoked_account_results"] = _query_account_tasks(
        ctx,
        (
            ("revoked_a", ctx["account_a"], ctx["task_a"], ctx["credential_a"]),
            ("retained_b", ctx["account_b"], ctx["task_b"], ctx["credential_b"]),
            ("absent", absent, ctx["task_a"], ctx["credential_a"]),
        ),
    )


@then(parsers.parse("revoked account access cannot {operation} its task while the retained account succeeds"))
def assert_revoked_account(ctx: dict, operation: str) -> None:
    results = ctx["revoked_account_results"]
    _assert_account_task(results, "retained_b", ctx["task_b"])
    for label in ("revoked_a", "absent"):
        _assert_private_account_refusal(results[(label, operation)])


def _assert_private_account_refusal(result: TransportResult) -> None:
    result.assert_wire_error("ACCOUNT_NOT_FOUND", recovery="terminal", field="account")
    problem = result.wire_error_object()
    assert problem is not None
    assert problem.get("details") is None


@when("the principal submits an authorized update to account A's buy under account A")
def update_under_own_account(ctx: dict) -> None:
    ctx["review_buy_id"] = ctx["buy_a"]
    _update_buy(ctx, ctx["buy_a"], ctx["account_a"], "Authorized account A update")


@when("the same principal attempts to update account A's buy under account B")
def update_under_wrong_account(ctx: dict) -> None:
    ctx["protected_buy_before"] = ctx["env"].buy_state(ctx["buy_a"])
    _update_buy(ctx, ctx["buy_a"], ctx["account_b"], "A different account must not queue this update")


@then("the update refuses the foreign-account buy without resource workflow or vendor effects")
def assert_wrong_account_update(ctx: dict) -> None:
    ctx["result"].assert_wire_error("MEDIA_BUY_NOT_FOUND", recovery="correctable")
    assert ctx["env"].buy_state(ctx["buy_a"]) == ctx["protected_buy_before"]


@given("each account has its own genuine caller-action task")
def caller_action_tasks_for_each_account(ctx: dict) -> None:
    env = ctx["env"]
    ctx["task_a"] = env.seed_buyer_action_task(ctx["task_a"], ctx["buy_a"], _BUYER_QUESTION)
    ctx["task_b"] = env.seed_buyer_action_task(ctx["task_b"], ctx["review_buy_id"], _BUYER_QUESTION)
    ctx["buyer_task_id"] = ctx["task_b"]


@given("each distinct caller has its own genuine caller-action task")
def caller_action_tasks_for_each_owner(ctx: dict) -> None:
    ctx["task_a"] = ctx["caller_action_a"]
    ctx["task_b"] = ctx["env"].seed_buyer_action_task(ctx["task_b"], ctx["review_buy_id"], _BUYER_QUESTION)
    ctx["buyer_task_id"] = ctx["task_b"]


@when("the buyer attempts to complete account A's caller-action task under account B")
def complete_foreign_account_task(ctx: dict) -> None:
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["task_a"])
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["task_a"], account=ctx["account_b"]),
        credential=ctx["credential_b"],
    )


@then("the foreign-account caller-action task remains unchanged and is not found")
def assert_foreign_account_task_not_writable(ctx: dict) -> None:
    assert ctx["env"].task_state(ctx["task_a"]) == ctx["protected_task_before"]
    ctx["result"].assert_wire_error("REFERENCE_NOT_FOUND", recovery="correctable")


@given("the actual update producer's processing state has no submitted receipt")
def processing_update_task(ctx: dict) -> None:
    ctx["processing_task_id"] = ctx["env"].seed_processing_update(ctx["review_task_id"], ctx["review_buy_id"])


@when("the buyer reads the processing update task")
def read_processing_task(ctx: dict) -> None:
    dispatch_via_client(
        ctx,
        "get_task_status",
        {"task_id": ctx["processing_task_id"], "account": ctx["request_kwargs"]["account"], "include_result": True},
    )


@then("the actual processing task is working and has no terminal result")
def assert_processing_task(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert (body["task_id"], body["task_type"], body["status"]) == (
        ctx["processing_task_id"],
        "update_media_buy",
        "working",
    )
    assert "result" not in body
    assert ctx["env"].task_state(ctx["processing_task_id"])["response_data"] is None


@when("the buyer attempts to complete the processing update task")
def complete_processing_task(ctx: dict) -> None:
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["processing_task_id"])
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["processing_task_id"], account=ctx["request_kwargs"]["account"]),
    )


@then("processing rejects caller completion without changing its state")
def assert_processing_not_writable(ctx: dict) -> None:
    assert ctx["env"].task_state(ctx["processing_task_id"]) == ctx["protected_task_before"]
    ctx["result"].assert_wire_error("REFERENCE_NOT_FOUND", recovery="correctable")


@when("the buyer syncs a creative needing seller review under account A")
def sync_creative_review(ctx: dict) -> None:
    dispatch_via_client(ctx, "sync_creatives", ctx["prepared_creative_request"])


@given(parsers.parse("a creative is prepared under the seller's {approval_mode} policy"))
def prepare_creative_request(ctx: dict, approval_mode: str) -> None:
    account = ctx["request_kwargs"]["account"]
    payload = ctx["env"].creative_request(account["account_id"], approval_mode=approval_mode)
    ctx["review_creative_id"] = payload["creatives"][0]["creative_id"]
    ctx["creative_account_a"] = deepcopy(account)
    ctx["prepared_creative_request"] = payload


@then("the actual creative was created for review")
def assert_synced_creative(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert [(creative["creative_id"], creative["action"]) for creative in body["creatives"]] == [
        (ctx["review_creative_id"], "created")
    ]


@when("the buyer lists the new creative review tasks under account A")
def list_creative_review(ctx: dict) -> None:
    dispatch_via_client(
        ctx,
        "list_tasks",
        {"account": ctx["creative_account_a"], "filters": {"task_type": "sync_creatives"}},
    )


@then("the served task list identifies the real creative review without a buy mapping")
def capture_creative_review_task(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["query_summary"] == {"total_matching": 1, "returned": 1}
    (task,) = body["tasks"]
    assert (task["task_type"], task["domain"], task["status"]) == ("sync_creatives", "media-buy", "submitted")
    env = ctx["env"]
    step = env.get_one(WorkflowStep, step_id=task["task_id"])
    assert (step.owner, step.status) == ("publisher", "requires_approval")
    assert (
        env.get_one(ObjectWorkflowMapping, step_id=step.step_id, object_type="creative").object_id
        == ctx["review_creative_id"]
    )
    assert env.query(ObjectWorkflowMapping, step_id=step.step_id, object_type="media_buy") == []
    ctx["creative_task_id"] = step.step_id


@given("the same principal has a distinct authorized account B for creative task queries")
def second_creative_account(ctx: dict) -> None:
    account = ctx["env"].prepare_task_caller("account", ctx["creative_account_a"]["account_id"])
    ctx["creative_account_b"] = {"account_id": account.account_id}


@when("the buyer reconciles the creative task under each selected account")
def reconcile_creative_accounts(ctx: dict) -> None:
    credential = ctx["env"].credential()
    ctx["creative_task_results"] = _query_account_tasks(
        ctx,
        (
            ("own_a", ctx["creative_account_a"], ctx["creative_task_id"], credential),
            ("foreign", ctx["creative_account_b"], ctx["creative_task_id"], credential),
        ),
    )


@then(parsers.parse("account B cannot {operation} the creative task while its account A controls succeed"))
def assert_creative_account_scope(ctx: dict, operation: str) -> None:
    results = ctx["creative_task_results"]
    _assert_account_task(results, "own_a", ctx["creative_task_id"])
    _assert_unavailable_task(results, operation)


@given(parsers.parse("the valid buy request assigns that actual {creative_status} creative"))
def assign_approved_creative(ctx: dict, creative_status: str) -> None:
    creative = ctx["env"].get_one(
        Creative,
        tenant_id=ctx["env"].tenant_id,
        principal_id=ctx["principal"].principal_id,
        creative_id=ctx["review_creative_id"],
    )
    assert creative.status == creative_status
    ctx["env"].set_product_format_ids(
        ctx["default_product"].product_id,
        [ctx["prepared_creative_request"]["creatives"][0]["format_id"]],
    )
    # Current declared legacy input, preserved deliberately until the B5 cutover.
    # No weights/routes are dropped and no canonical execution claim is made.
    ctx["request_kwargs"]["packages"][0]["creative_ids"] = [creative.creative_id]


@given("the actual request registers its task callback at the real receiver")
def register_real_task_callback(ctx: dict) -> None:
    from tests.bdd.steps.generic.given_config import attach_push_notification_config

    attach_push_notification_config(ctx, ctx["env"].webhook_destination())
    ctx["request_kwargs"]["push_notification_config"]["token"] = mint_id("buyer-callback-token")
    ctx["push_notification_config"] = deepcopy(ctx["request_kwargs"]["push_notification_config"])
    ctx["request_kwargs"]["context"] = {"buyer": {"campaign": "Task webhook correlation", "tags": [1, False, None]}}
    ctx["initial_webhook_request"] = deepcopy(ctx["request_kwargs"])


@then("no task callback is emitted for the initial submitted response")
def assert_initial_task_callback(ctx: dict) -> None:
    assert ctx["env"].observe_task_deliveries(ctx["review_task_id"], timeout=1) == []


@when("the publisher approves that actual pending workflow through the Admin UI")
def approve_actual_workflow(ctx: dict) -> None:
    ctx["publisher_approval"] = ctx["env"].admin_request(
        ctx["env"].tenant_id,
        "POST",
        f"workflows/{ctx['review_context_id']}/steps/{ctx['review_task_id']}/approve",
    )


@then("exactly one completed callback identifies that actual task")
def assert_one_completed_callback(ctx: dict) -> None:
    response = ctx["publisher_approval"]
    assert response.status_code == 200
    assert response.get_json() == {"success": True}
    _capture_completed_callback(ctx)


def _capture_completed_callback(ctx: dict) -> None:
    request, event = ctx["env"].single_task_delivery(ctx["review_task_id"])
    assert event.status == "completed"
    assert event.task_id == ctx["review_task_id"]
    assert event.operation_id == ctx["push_notification_config"]["operation_id"]
    assert event.token == ctx["push_notification_config"]["token"]
    assert request.json().get("context") == ctx["initial_webhook_request"]["context"]
    buy = ctx["env"].get_one(MediaBuy, tenant_id=ctx["env"].tenant_id, media_buy_id=ctx["review_buy_id"])
    ctx["env"].get_session().refresh(buy)
    result = request.json()["result"]
    assert (result["status"], result["media_buy_id"]) == ("completed", buy.media_buy_id)
    assert datetime.fromisoformat(result["confirmed_at"].replace("Z", "+00:00")) == buy.confirmed_at
    assert result["revision"] == buy.revision
    assert "workflow_step_id" not in result
    ctx["terminal_delivery"] = request
    ctx.setdefault("completed_task_state", ctx["env"].task_state(ctx["review_task_id"]))


@then("the completed task stays completed without another callback")
def assert_completed_approval_not_reopened(ctx: dict) -> None:
    response = ctx["publisher_approval"]
    assert (response.status_code, response.get_json()) == (200, {"success": True})
    dispatch_via_client(
        ctx, "get_task_status", {"task_id": ctx["review_task_id"], "account": ctx["request_kwargs"]["account"]}
    )
    assert wire_dict(ctx)["status"] == "completed"
    assert ctx["env"].task_state(ctx["review_task_id"]) == ctx["completed_task_state"]
    _capture_completed_callback(ctx)


@when(parsers.parse("the publisher completes approval through the {entry_point} entry point"))
def approve_through_entrypoint(ctx: dict, entry_point: str) -> None:
    env = ctx["env"]
    ctx["approval_entrypoint"] = entry_point
    if entry_point == "media-buy":
        ctx["publisher_approval"] = env.admin_request(
            env.tenant_id, "POST", f"media-buy/{ctx['review_buy_id']}/approve", data={"action": "approve"}
        )
    else:
        assert entry_point == "creative"
        held = env.admin_request(
            env.tenant_id,
            "POST",
            f"workflows/{ctx['review_context_id']}/steps/{ctx['review_task_id']}/approve",
        )
        assert (held.status_code, held.get_json()) == (200, {"success": True})
        buy = env.get_one(MediaBuy, media_buy_id=ctx["review_buy_id"], tenant_id=env.tenant_id)
        env.get_session().refresh(buy)
        assert buy.status == "pending_creatives"
        assert buy.confirmed_at is None
        assert env.observe_task_deliveries(ctx["review_task_id"], timeout=1) == []
        ctx["publisher_approval"] = env.admin_request(
            env.tenant_id, "POST", f"creatives/review/{ctx['review_creative_id']}/approve", json={}
        )


@then("that entry point completes the real task and sends exactly one callback")
def assert_entrypoint_completion(ctx: dict) -> None:
    response = ctx["publisher_approval"]
    if ctx["approval_entrypoint"] == "media-buy":
        assert response.status_code == 302
        assert ctx["review_buy_id"] in response.headers["Location"]
    else:
        assert response.status_code == 200
        assert response.get_json() == {"success": True, "status": "approved"}
    _capture_completed_callback(ctx)
    dispatch_via_client(
        ctx, "get_task_status", {"task_id": ctx["review_task_id"], "account": ctx["request_kwargs"]["account"]}
    )
    assert wire_dict(ctx)["status"] == "completed"


@when("the buyer polls the completed task with its result and history flags")
def query_terminal_flags(ctx: dict) -> None:
    results = {}
    for name, flags in (
        ("default", {}),
        ("result", {"include_result": True}),
        ("history", {"include_history": True}),
    ):
        dispatch_via_client(
            ctx,
            "get_task_status",
            {"task_id": ctx["review_task_id"], "account": ctx["request_kwargs"]["account"], **flags},
        )
        results[name] = ctx["result"]
    ctx["terminal_flag_results"] = results


@then("the real terminal task flags expose only the requested actual artifact and exchanges")
def assert_terminal_flags(ctx: dict) -> None:
    bodies = {name: wire_dict({"result": result}) for name, result in ctx["terminal_flag_results"].items()}
    for body in bodies.values():
        assert (body["task_id"], body["status"]) == (ctx["review_task_id"], "completed")
    assert "result" not in bodies["default"]
    assert "history" not in bodies["default"]
    assert "history" not in bodies["result"]
    assert "result" not in bodies["history"]
    result = bodies["result"]["result"]
    assert result["media_buy_id"] == ctx["review_buy_id"]
    assert result["packages"]
    assert result == ctx["terminal_delivery"].json()["result"]
    history = bodies["history"]["history"]
    assert [entry["type"] for entry in history] == ["request", "response"]
    assert history[0]["data"]["account"] == ctx["request_kwargs"]["account"]
    assert history[0]["data"]["packages"][0]["product_id"] == ctx["request_kwargs"]["packages"][0]["product_id"]
    assert history[1]["data"]["media_buy_id"] == ctx["review_buy_id"]
    assert history[1]["data"]["packages"] == result["packages"]
    assert datetime.fromisoformat(history[0]["timestamp"]) == ctx["review_created_at"]
    assert (
        datetime.fromisoformat(history[1]["timestamp"]) == ctx["env"].task_state(ctx["review_task_id"])["completed_at"]
    )


@given("a task identifier that is absent from the actual store")
def absent_task_id(ctx: dict) -> None:
    ctx["absent_task_id"] = ctx["env"].absent_workflow_step_id()


@when("the buyer queries that absent task under its selected account")
def query_absent_task(ctx: dict) -> None:
    dispatch_via_client(
        ctx, "get_task_status", {"task_id": ctx["absent_task_id"], "account": ctx["request_kwargs"]["account"]}
    )


@then("the absent task is refused on the wire")
def assert_absent_task(ctx: dict) -> None:
    ctx["result"].assert_wire_error("REFERENCE_NOT_FOUND", recovery="correctable")


@when("the buyer repeats that completed caller action")
def repeat_completed_action(ctx: dict) -> None:
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["buyer_task_id"])
    dispatch_via_client(
        ctx,
        "complete_task",
        CompleteTaskRequestFactory.payload(task_id=ctx["buyer_task_id"], account=ctx["request_kwargs"]["account"]),
        credential=ctx.get("credential_b", NO_IDENTITY_OVERRIDE),
    )


@then("the completed action reports a conflict without another write")
def assert_terminal_action_conflict(ctx: dict) -> None:
    ctx["result"].assert_wire_error("CONFLICT", recovery="transient")
    assert ctx["env"].task_state(ctx["buyer_task_id"]) == ctx["protected_task_before"]


@when("the buyer attempts to complete the revoked account's action and an absent account's action")
def complete_with_inaccessible_account(ctx: dict) -> None:
    ctx["protected_task_before"] = ctx["env"].task_state(ctx["task_a"])
    results = []
    for account in (ctx["account_a"], {"account_id": ctx["env"].absent_task_account_id()}):
        dispatch_via_client(
            ctx,
            "complete_task",
            CompleteTaskRequestFactory.payload(task_id=ctx["task_a"], account=account),
        )
        results.append(ctx["result"])
    ctx["inaccessible_completion_results"] = results


@then("both account refusals leave the actual action unchanged and disclose no private account facts")
def assert_inaccessible_completion(ctx: dict) -> None:
    assert ctx["env"].task_state(ctx["task_a"]) == ctx["protected_task_before"]
    for result in ctx["inaccessible_completion_results"]:
        _assert_private_account_refusal(result)


@when("the second caller submits an authorized update to its own buy")
def update_current_callers_own_buy(ctx: dict) -> None:
    _update_buy(ctx, ctx["review_buy_id"], ctx["account_b"], "The current caller's authorized update")


@when("the buyer submits an update naming a buy absent from the actual store")
def update_absent_buy(ctx: dict) -> None:
    absent_id = mint_id("absent-media-buy")
    assert ctx["env"].get_one(MediaBuy, tenant_id=ctx["env"].tenant_id, media_buy_id=absent_id) is None
    ctx["protected_buy_before"] = ctx["env"].buy_state(ctx["review_buy_id"])
    _update_buy(ctx, absent_id, ctx["request_kwargs"]["account"], "An absent buy cannot be updated")


@then("the absent buy is refused on the wire without changing the existing buy")
def assert_absent_buy_update(ctx: dict) -> None:
    ctx["result"].assert_wire_error(
        "MEDIA_BUY_NOT_FOUND",
        recovery="correctable",
        details={"media_buy_id": ctx["last_update_request"]["media_buy_id"]},
    )
    assert ctx["env"].buy_state(ctx["review_buy_id"]) == ctx["protected_buy_before"]


@then("an inline completed response emits no task callback at the healthy receiver")
def assert_inline_task_silence(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["status"] == "completed"
    assert "task_id" not in body
    assert body["context"] == ctx["initial_webhook_request"]["context"]
    env = ctx["env"]
    (mapping,) = env.query(ObjectWorkflowMapping, object_type="media_buy", object_id=body["media_buy_id"])
    assert env.observe_task_deliveries(mapping.step_id, timeout=1) == []
    ctx["inline_buy_id"] = body["media_buy_id"]


@when("the buyer replays its exact initial pending request after completion")
def replay_initial_submitted(ctx: dict) -> None:
    ctx["replay_buy_before"] = ctx["env"].buy_state(ctx["review_buy_id"])
    dispatch_via_client(ctx, "create_media_buy", deepcopy(ctx["initial_webhook_request"]))


@then("the same pending receipt is replayed without another booking or callback")
def assert_pending_replay_no_callback(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert (body["status"], body["task_id"], body["replayed"]) == ("submitted", ctx["review_task_id"], True)
    assert ctx["env"].buy_state(ctx["review_buy_id"]) == ctx["replay_buy_before"]
    _capture_completed_callback(ctx)


@given("a fresh pending request retains the same healthy receiver")
def fresh_pending_webhook_request(ctx: dict) -> None:
    ctx["request_kwargs"]["idempotency_key"] = mint_id("later-pending-booking")
    register_real_task_callback(ctx)


@given(parsers.parse("the inline request will be {outcome} before returning"))
def prepare_inline_failure(ctx: dict, outcome: str) -> None:
    assert outcome in {"failed", "refused"}
    ctx["inline_failure"] = outcome
    ctx["env"].configure_inline_failure(outcome)
    if outcome == "refused":
        ctx["valid_inline_budget"] = ctx["request_kwargs"]["packages"][0]["budget"]
        ctx["request_kwargs"]["packages"][0]["budget"] = 0


@then("the terminal error emits no task callback at the healthy receiver")
def assert_failed_inline_silence(ctx: dict) -> None:
    if ctx["inline_failure"] == "failed":
        ctx["result"].assert_wire_error("SERVICE_UNAVAILABLE", recovery="transient")
    else:
        ctx["result"].assert_wire_error("BUDGET_TOO_LOW", recovery="correctable")
        ctx["request_kwargs"]["packages"][0]["budget"] = ctx["valid_inline_budget"]
    assert ctx["env"].observe_task_deliveries(None, timeout=1) == []
    ctx["env"].configure_inline_failure("none")


@when("the buyer registers a callback for a synchronous creative review request")
def sync_inline_creative_callback(ctx: dict) -> None:
    from tests.bdd.steps.generic.given_config import attach_push_notification_config

    attach_push_notification_config(ctx, ctx["env"].webhook_destination())
    payload = deepcopy(ctx["prepared_creative_request"])
    payload["push_notification_config"] = deepcopy(ctx["push_notification_config"])
    dispatch_via_client(ctx, "sync_creatives", payload)


@when("the publisher approves that synchronously returned creative through the Admin UI")
def approve_inline_creative(ctx: dict) -> None:
    ctx["publisher_approval"] = ctx["env"].admin_request(
        ctx["env"].tenant_id, "POST", f"creatives/review/{ctx['review_creative_id']}/approve", json={}
    )


@then("the creative review changes state without synthesizing a task callback")
def assert_sync_creative_silence(ctx: dict) -> None:
    response = ctx["publisher_approval"]
    assert (response.status_code, response.get_json()) == (200, {"success": True, "status": "approved"})
    creative = ctx["env"].get_one(
        Creative,
        tenant_id=ctx["env"].tenant_id,
        principal_id=ctx["principal"].principal_id,
        creative_id=ctx["review_creative_id"],
    )
    ctx["env"].get_session().refresh(creative)
    assert creative.status == "approved"
    assert ctx["env"].observe_task_deliveries(None, timeout=1) == []


@then("the inline booking supplies its real package for update notification checks")
def capture_inline_update_buy(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["status"] == "completed" and "task_id" not in body
    ctx["inline_buy_id"] = body["media_buy_id"]
    (package,) = body["packages"]
    ctx["inline_package_id"] = package["package_id"]
    ctx["inline_original_name"] = ctx["env"].get_one(MediaBuy, media_buy_id=body["media_buy_id"]).name
    ctx["env"].observe_task_deliveries(None, timeout=1)
    ctx["initial_update_delivery_count"] = len(ctx["env"].task_deliveries(None))


@when(parsers.parse("the buyer submits a real {kind} update with its callback"))
def update_inline_webhook_buy(ctx: dict, kind: str) -> None:
    assert kind in {"assignment-only", "compound"}
    env = ctx["env"]
    payload = env.replacement_creative_request(
        ctx["request_kwargs"]["account"], ctx["prepared_creative_request"]["creatives"][0]["format_id"]
    )
    dispatch_via_client(ctx, "sync_creatives", payload)
    assert wire_dict(ctx)["creatives"][0]["action"] == "created"
    ctx["replacement_creative_id"] = payload["creatives"][0]["creative_id"]
    request = UpdateMediaBuyRequestFactory.payload(
        media_buy_id=ctx["inline_buy_id"],
        account=ctx["request_kwargs"]["account"],
        packages=[
            {
                "package_id": ctx["inline_package_id"],
                "creative_assignments": [{"creative_id": ctx["replacement_creative_id"], "weight": 100}],
            }
        ],
        push_notification_config=ctx["push_notification_config"],
        context=ctx["request_kwargs"]["context"],
    )
    if kind == "compound":
        request["name"] = "Replacement creative and campaign title"
    ctx["inline_update_request"] = deepcopy(request)
    dispatch_via_client(ctx, "update_media_buy", request)


@then("the completed update and exact replay add no logical completion callback")
def assert_inline_update_and_replay_silence(ctx: dict) -> None:
    from src.core.database.models import CreativeAssignment

    body = wire_dict(ctx)
    assert body["status"] == "completed" and "task_id" not in body
    env = ctx["env"]
    assignments = env.query(CreativeAssignment, media_buy_id=ctx["inline_buy_id"], package_id=ctx["inline_package_id"])
    assert [(a.creative_id, a.weight) for a in assignments] == [(ctx["replacement_creative_id"], 100)]
    buy = env.get_one(MediaBuy, tenant_id=env.tenant_id, media_buy_id=ctx["inline_buy_id"])
    env.get_session().refresh(buy)
    assert buy.name == ctx["inline_update_request"].get("name", ctx["inline_original_name"])
    before = env.buy_state(ctx["inline_buy_id"])
    env.observe_task_deliveries(None, timeout=1)
    assert len(env.task_deliveries(None)) == ctx["initial_update_delivery_count"]
    dispatch_via_client(ctx, "update_media_buy", deepcopy(ctx["inline_update_request"]))
    replay = wire_dict(ctx)
    assert replay["status"] == "completed" and replay["replayed"] is True
    assert env.buy_state(ctx["inline_buy_id"]) == before
    env.observe_task_deliveries(None, timeout=1)
    assert len(env.task_deliveries(None)) == ctx["initial_update_delivery_count"]


@when("the publisher rejects the actual pending buy through the Admin UI")
def reject_actual_pending_buy(ctx: dict) -> None:
    ctx.setdefault("rejection_buy_before", ctx["env"].get_one(MediaBuy, media_buy_id=ctx["review_buy_id"]).revision)
    ctx["other_pending_deliveries_before_rejection"] = len(ctx["env"].task_deliveries(ctx["other_pending_task_id"]))
    ctx["publisher_approval"] = ctx["env"].admin_request(
        ctx["env"].tenant_id,
        "POST",
        f"media-buy/{ctx['review_buy_id']}/approve",
        data={"action": "reject", "reason": "Budget too low"},
    )


@then("one rejected callback carries the actual task and terminal rejection facts")
def assert_pending_rejection_callback(ctx: dict) -> None:
    assert ctx["publisher_approval"].status_code == 302
    env = ctx["env"]
    request, event = env.single_task_delivery(ctx["review_task_id"])
    assert len(env.task_deliveries(ctx["other_pending_task_id"])) == ctx["other_pending_deliveries_before_rejection"]
    body = request.json()
    assert (event.task_id, event.operation_id, event.status) == (
        ctx["review_task_id"],
        ctx["push_notification_config"]["operation_id"],
        "rejected",
    )
    assert event.token == ctx["push_notification_config"]["token"]
    assert body.get("context") == ctx["initial_webhook_request"]["context"]
    result = body["result"]
    assert result["status"] == "rejected" and not result.get("confirmed_at")
    (error,) = result["errors"]
    assert (error["code"], error["recovery"], error["details"]["rejection_reason"]) == (
        "MEDIA_BUY_REJECTED",
        "terminal",
        "Budget too low",
    )
    buy = env.get_one(MediaBuy, tenant_id=env.tenant_id, media_buy_id=ctx["review_buy_id"])
    env.get_session().refresh(buy)
    assert (buy.status, buy.confirmed_at, buy.revision) == ("rejected", None, ctx["rejection_buy_before"] + 1)
    dispatch_via_client(
        ctx, "get_task_status", {"task_id": ctx["review_task_id"], "account": ctx["request_kwargs"]["account"]}
    )
    assert wire_dict(ctx)["status"] == "rejected"


@then("the creative response is inline completed without a task handle")
def assert_sync_creative_inline_receipt(ctx: dict) -> None:
    body = wire_dict(ctx)
    assert body["status"] == "completed" and "task_id" not in body


@when("a distinct pending operation registers at the same receiver")
@when("a distinct pending operation registers at the same receiver before the first is rejected")
def register_another_pending_operation(ctx: dict) -> None:
    first = {
        "review_task_id": deepcopy(ctx["review_task_id"]),
        "review_buy_id": deepcopy(ctx["review_buy_id"]),
        "review_context_id": deepcopy(ctx["review_context_id"]),
        "review_created_at": deepcopy(ctx["review_created_at"]),
        "review_tool": deepcopy(ctx["review_tool"]),
        "push_notification_config": deepcopy(ctx["push_notification_config"]),
        "request_kwargs": deepcopy(ctx["request_kwargs"]),
        "initial_webhook_request": deepcopy(ctx["initial_webhook_request"]),
    }
    # Completing the receiver control must not change the original buy's executable
    # creative inputs: uploading its shared creative would invalidate its approval plan.
    if first["request_kwargs"]["packages"][0].get("creative_ids"):
        replacement = ctx["env"].replacement_creative_request(
            first["request_kwargs"]["account"], ctx["prepared_creative_request"]["creatives"][0]["format_id"]
        )
        dispatch_via_client(ctx, "sync_creatives", replacement)
        replacement_id = replacement["creatives"][0]["creative_id"]
        assert [(creative["creative_id"], creative["action"]) for creative in wire_dict(ctx)["creatives"]] == [
            (replacement_id, "created")
        ]
        assert replacement_id != ctx["review_creative_id"]
        ctx["request_kwargs"]["packages"][0]["creative_ids"] = [replacement_id]
    fresh_pending_webhook_request(ctx)
    dispatch_via_client(ctx, "create_media_buy", ctx["request_kwargs"])
    capture_actual_review_task(ctx)
    assert ctx["review_task_id"] != first["review_task_id"]
    assert ctx["review_buy_id"] != first["review_buy_id"]
    assert ctx["push_notification_config"]["operation_id"] != first["push_notification_config"]["operation_id"]
    ctx["other_pending_task_id"] = ctx["review_task_id"]
    ctx["other_pending_operation_id"] = ctx["push_notification_config"]["operation_id"]
    ctx.update(
        review_task_id=first["review_task_id"],
        review_buy_id=first["review_buy_id"],
        review_context_id=first["review_context_id"],
        review_created_at=first["review_created_at"],
        review_tool=first["review_tool"],
        push_notification_config=first["push_notification_config"],
        request_kwargs=first["request_kwargs"],
        initial_webhook_request=first["initial_webhook_request"],
    )


@when("the publisher completes the distinct operation to prove the receiver is healthy")
def complete_other_pending_operation(ctx: dict) -> None:
    response = ctx["env"].approve_task_by_id(ctx["other_pending_task_id"])
    assert (response.status_code, response.get_json()) == (200, {"success": True})


@then("the receiver captures that distinct operation's real completion")
def assert_other_operation_receiver_liveness(ctx: dict) -> None:
    _, event = ctx["env"].single_task_delivery(ctx["other_pending_task_id"])
    assert (event.task_id, event.operation_id, event.status) == (
        ctx["other_pending_task_id"],
        ctx["other_pending_operation_id"],
        "completed",
    )


@given("the original task predates origin metadata and retains its real cached submitted receipt")
def remove_private_origin_marker(ctx: dict) -> None:
    ctx["env"].omit_initial_status_with_cached_receipt(ctx["review_task_id"], ctx["review_buy_id"])


@then("the original task restores its initial status without changing its completed result")
def assert_restored_initial_status(ctx: dict) -> None:
    state = ctx["env"].task_state(ctx["review_task_id"])
    assert state["status"] == "completed"
    assert state["transaction_details"]["adcp_initial_response_status"] == "submitted"
    assert state["response_data"]["status"] == "completed"
