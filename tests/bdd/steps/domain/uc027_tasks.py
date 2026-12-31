"""UC-027. Every request crosses the selected transport, including cursor continuations."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from pytest_bdd import given, parsers, then, when

from src.core.schemas import GetTaskStatusResponse, ListTasksResponse
from tests.bdd.steps._outcome_helpers import wire_dict, wire_field
from tests.bdd.steps.domain.uc002_task_query import _seed_table
from tests.bdd.steps.generic._dispatch import dispatch_via_client
from tests.factories import ContextFactory, PrincipalFactory, TenantFactory, WorkflowStepFactory
from tests.factories.mint import mint_id
from tests.harness.transport import NO_IDENTITY_OVERRIDE

_RESULT = {"media_buy_id": "mb_1", "packages": []}
_REQUEST = {"packages": [{"product_id": "prod_1"}]}
_TRACE = {"trace_id": "task-round-trip"}
_CREATED = datetime(2026, 1, 15, tzinfo=UTC)


@given(parsers.parse("the target workflow step is {state}"))
def given_workflow_step(ctx: dict, state: str) -> None:
    ctx["original_state"] = "pending" if state == "sibling" else state
    if state == "missing":
        ctx["workflow_id"] = mint_id("absent")
        return
    principal = ctx["principal"]
    if state == "foreign":
        principal = PrincipalFactory(tenant=TenantFactory())
        state = "pending"
    if state == "sibling":
        principal = PrincipalFactory(tenant=ctx["tenant"])
        state = "pending"
    step = WorkflowStepFactory(
        context=ContextFactory(principal=principal),
        status=state,
        created_at=_CREATED,
        completed_at=_CREATED + timedelta(minutes=5) if state in {"failed", "completed"} else None,
        error_message="Order declined" if state == "failed" else None,
        request_data=_REQUEST,
        response_data=_RESULT if state == "completed" else None,
    )
    ctx["workflow_id"] = step.step_id


def _send(ctx: dict, tool: str, request: dict) -> None:
    dispatch_via_client(
        ctx, tool, {**request, "context": _TRACE}, credential=ctx.get("credential", NO_IDENTITY_OVERRIDE)
    )


@when(parsers.parse("the buyer polls get_task_status with {options}"))
def when_poll(ctx: dict, options: str) -> None:
    ctx["poll_options"] = json.loads(options)
    _send(ctx, "get_task_status", {"task_id": ctx["workflow_id"], **ctx["poll_options"]})


@when(parsers.parse("the buyer submits complete_task with {options}"))
def when_complete(ctx: dict, options: str) -> None:
    ctx["completion"] = json.loads(options)
    _send(ctx, "complete_task", {"task_id": ctx["workflow_id"], **ctx["completion"]})


@then(parsers.parse("the task request is refused with {code}"))
def then_task_error(ctx: dict, code: str) -> None:
    ctx["result"].assert_wire_error(code)
    if "completion" in ctx:
        assert _transition_records(ctx) == []
        if ctx["original_state"] not in {"foreign", "missing"}:
            assert _stored_task(ctx).status == ctx["original_state"]


def _stored_task(ctx: dict):
    return next(step for step in ctx["env"].get_workflow_steps() if step.step_id == ctx["workflow_id"])


def _transition_records(ctx: dict) -> list:
    return [
        row
        for row in ctx["env"].get_audit_logs(operation="complete_task")
        if (row.details or {}).get("task_id") == ctx["workflow_id"] and row.success
    ]


@then(parsers.parse("the task transition to {status} is persisted and audited"))
def then_completed(ctx: dict, status: str) -> None:
    body = wire_dict(ctx)
    assert body["task_id"] == ctx["workflow_id"]
    assert body["status"] == status
    assert body["context"] == _TRACE
    principal = ctx["principal"].principal_id
    assert body["completed_by"] == principal
    stored = _stored_task(ctx)
    assert stored.status == status
    assert datetime.fromisoformat(body["completed_at"]) == stored.completed_at
    assert abs(datetime.now(UTC) - stored.completed_at) < timedelta(minutes=1)
    request = ctx["completion"]
    if status == "completed":
        assert stored.response_data == request.get(
            "response_data", {"manually_completed": True, "completed_by": principal}
        )
    else:
        assert stored.error_message == request.get("error_message", "Task marked as failed manually")
    (record,) = _transition_records(ctx)
    assert record.principal_id == principal
    assert record.details["original_status"] == ctx["original_state"]
    assert record.details["new_status"] == status


@then(parsers.parse("the poll returns the seeded {status} task"))
def then_polled(ctx: dict, status: str) -> None:
    body = wire_dict(ctx)
    GetTaskStatusResponse.revive(body)
    assert body["task_id"] == ctx["workflow_id"]
    assert body["status"] == status
    assert body["task_type"] == "create_media_buy"
    assert body["protocol"] == "media-buy"
    assert body["context"] == _TRACE
    created = ctx.get("listed_creation", _CREATED)
    assert datetime.fromisoformat(body["created_at"]) == created
    terminal = status in {"completed", "failed"}
    assert datetime.fromisoformat(body["updated_at"]) == (created + timedelta(minutes=5) if terminal else created)
    if status == "failed":
        assert body["message"] == "Order declined"
    if status == "completed" and ctx["poll_options"].get("include_result"):
        assert body["result"] == _RESULT
    else:
        assert "result" not in body
    if ctx["poll_options"].get("include_history"):
        expected = [("request", {"context": {"label": "nikeXq1"}} if "listed_creation" in ctx else _REQUEST)]
        if status == "completed":
            expected.append(("response", _RESULT))
        assert [(entry["type"], entry["data"]) for entry in body["history"]] == expected
    else:
        assert "history" not in body


@then(parsers.parse("the status schema refuses the {mutation} protocol variant"))
def then_invalid_protocol(ctx: dict, mutation: str) -> None:
    body = dict(wire_dict(ctx))
    GetTaskStatusResponse.revive(body)
    protocol = body.pop("protocol")
    if mutation == "legacy":
        body["domain"] = protocol
    elif mutation == "unknown":
        body["protocol"] = "broadcast"
    else:
        assert mutation == "missing"
    with pytest.raises(ValidationError) as invalid:
        GetTaskStatusResponse.revive(body)
    assert invalid.value.errors()[0]["loc"] == ("protocol",)


@given(parsers.parse("the buyer’s dated workflow task count is {count:d}"))
def given_list_tasks(ctx: dict, count: int) -> None:
    """The six known tasks rotate. Timestamp and id order are independent."""
    context = ContextFactory(principal=ctx["principal"])
    # A second buyer must affect neither the list nor its totals.
    WorkflowStepFactory(context=ContextFactory(principal=PrincipalFactory(tenant=ctx["tenant"])))
    tasks = {}
    for index in range(count):
        cycle, row = divmod(index, 6)
        task = _seed_table(_CREATED + timedelta(days=cycle))[row]
        step = WorkflowStepFactory(
            context=context,
            tool_name=task.tool_name,
            status=task.stored_status,
            created_at=task.created_at,
            completed_at=task.completed_at,
            request_data={"context": {"label": "nike_q1" if index == 1 else "nikeXq1"}},
        )
        tasks[step.step_id] = task
    ctx["seeded_tasks"] = tasks


@when(parsers.parse("the buyer calls list_tasks with {query}"))
def when_list(ctx: dict, query: str) -> None:
    request = json.loads(query)
    filters = request.get("filters", {})
    if "task_ids" in filters:
        ids = list(ctx["seeded_tasks"])
        selection = filters["task_ids"]
        if isinstance(selection, int):
            filters["task_ids"] = [ids[0], *[f"absent-{i}" for i in range(1, selection)]]
        else:
            filters["task_ids"] = [ids[i] for i in selection]
    ctx["task_query"] = request
    _send(ctx, "list_tasks", request)


@when("the buyer follows the returned task cursor")
def when_next_page(ctx: dict) -> None:
    ctx["first_page_ids"] = [item["task_id"] for item in wire_field(ctx, "tasks")]
    request = ctx["task_query"]
    request["pagination"]["cursor"] = wire_field(ctx, "pagination.cursor")
    _send(ctx, "list_tasks", request)


@then(parsers.parse("the task page matches {selection} in {field} {direction} order"))
def then_task_page(ctx: dict, selection: str, field: str, direction: str) -> None:
    seeded = ctx["seeded_tasks"]
    body = wire_dict(ctx)
    ListTasksResponse.revive(body)
    assert body["context"] == _TRACE
    ids = list(seeded)
    chosen = ids if selection == "all" else [ids[i] for i in json.loads(selection)]
    ordered = sorted(sorted(chosen), key=lambda key: seeded[key].sort_key(field), reverse=direction == "desc")
    request = ctx["task_query"]
    size = request.get("pagination", {}).get("max_results", 50)
    first = ctx.get("first_page_ids", [])
    if first:
        assert first == ordered[:size]
    page = ordered[len(first) : len(first) + size]
    assert [item["task_id"] for item in body["tasks"]] == page
    for item in body["tasks"]:
        expected = seeded[item["task_id"]]
        assert (item["task_type"], item["status"], item["domain"]) == (
            expected.task_type,
            expected.status,
            expected.protocol,
        )
    summary = body["query_summary"]
    assert summary["total_matching"] == len(chosen)
    assert summary["returned"] == len(page)
    assert summary["returned"] <= summary["total_matching"]
    assert summary["status_breakdown"] == Counter(seeded[key].status for key in page)
    assert summary["domain_breakdown"] == Counter(seeded[key].protocol for key in page)
    assert sorted(summary["filters_applied"]) == sorted(request.get("filters", {}))
    assert summary["sort_applied"] == {"field": field, "direction": direction}
    pagination = body["pagination"]
    more = len(first) + len(page) < len(chosen)
    assert pagination["total_count"] == len(chosen)
    assert pagination["has_more"] is more
    assert bool(pagination.get("cursor")) is more


@then(parsers.parse("the poll omits {field}"))
def then_poll_omits(ctx: dict, field: str) -> None:
    assert field not in wire_dict(ctx)


@when("the buyer polls the first listed task with history")
def when_poll_listed(ctx: dict) -> None:
    listed = wire_field(ctx, "tasks")[0]
    ctx["workflow_id"] = listed["task_id"]
    ctx["listed_creation"] = ctx["seeded_tasks"][listed["task_id"]].created_at
    ctx["poll_options"] = {"include_history": True}
    _send(ctx, "get_task_status", {"task_id": ctx["workflow_id"], **ctx["poll_options"]})


@then("the selected task history contains its stored request")
def then_selected_history(ctx: dict) -> None:
    assert wire_field(ctx, "task_id") == ctx["workflow_id"]
    assert wire_field(ctx, "history")[0]["data"]["context"] == {"label": "nikeXq1"}


@then("the task list schema rejects inconsistent page counts")
def then_reject_bad_counts(ctx: dict) -> None:
    body = wire_dict(ctx)
    for field, value in (("returned", len(body["tasks"]) + 1), ("total_matching", 0)):
        summary = {**body["query_summary"], field: value}
        with pytest.raises(ValidationError, match=f"query_summary[.]{field}"):
            ListTasksResponse.revive({**body, "query_summary": summary})
