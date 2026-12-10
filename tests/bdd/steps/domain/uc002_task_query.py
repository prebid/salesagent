"""BDD step definitions for UC-002: list_tasks filtering and sorting.

The contract is protocol/list-tasks-request.json at the pin: filtering is nested under
``filters`` (``task_type``/``task_types``, ``status``/``statuses``, ``protocol``/``protocols``,
each plural with ``minItems: 1``) and sorting under ``sort: {field, direction}``, ``field`` in
created_at/updated_at/status/task_type/protocol (default created_at), ``direction`` in
enums/sort-direction.json (default desc).

list_tasks is registered on every transport (``src/core/tools/registry.py``), so the When
dispatches through the transport-generic client, which takes the tool by name: the scenarios
sit on the UC-002 catch-all row, whose env's own verb is create_media_buy. The request goes
as a RAW payload because the refusal rows send values the pinned model cannot hold.

The Given seeds six tasks of the caller's own, through the factories, with distinct
statuses, three task types and creation and completion times arranged so that every sort
field orders them differently. Each seeded task states, as literals, the task_type, status
and protocol the pin says a buyer reads for it; the Thens compare the wire against those, so
production's own vocabulary maps are graded rather than reused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import wire_absent, wire_field
from tests.bdd.steps.generic._dispatch import dispatch_via_client
from tests.factories import ContextFactory, WorkflowStepFactory
from tests.harness.admin_workflow_step_review import (
    WEBHOOK_CREDENTIAL,
    WEBHOOK_TOKEN,
    stored_webhook_documents,
    webhook_url,
)


@dataclass(frozen=True)
class _SeededTask:
    """One seeded task: what is stored, and what the pin says a buyer reads for it."""

    tool_name: str
    stored_status: str
    created_at: datetime
    completed_at: datetime | None
    task_type: str
    status: str
    protocol: str

    @property
    def updated_at(self) -> datetime:
        """The last instant the task changed: its completion, else its creation."""
        return self.completed_at or self.created_at

    def sort_key(self, field: str) -> Any:
        """The value ``sort.field`` orders this task by."""
        return getattr(self, field)


def _seed_table(now: datetime) -> list[_SeededTask]:
    """The six tasks. Every status a stored step can carry, three task types, all media-buy.

    By creation the newest is the rejected one; by update it is the completed one; by
    status the first is ``completed``. So a sort that ignores ``sort.field`` puts the wrong
    task first for every field but created_at, and one that ignores ``sort.direction``
    reverses all of them. The statuses and task types differ in their first letter, so their
    order cannot depend on the database collation.
    """

    def ago(minutes: int) -> datetime:
        return now - timedelta(minutes=minutes)

    return [
        _SeededTask("create_media_buy", "pending", ago(600), None, "create_media_buy", "submitted", "media-buy"),
        _SeededTask("update_media_buy", "in_progress", ago(500), None, "update_media_buy", "working", "media-buy"),
        _SeededTask(
            "sync_creatives", "requires_approval", ago(400), None, "sync_creatives", "input-required", "media-buy"
        ),
        _SeededTask("sync_creatives", "completed", ago(300), ago(10), "sync_creatives", "completed", "media-buy"),
        _SeededTask("update_media_buy", "failed", ago(200), ago(150), "update_media_buy", "failed", "media-buy"),
        # No completion time: the admin's reject (operations.py) sets the status and nothing else.
        _SeededTask("create_media_buy", "rejected", ago(100), None, "create_media_buy", "rejected", "media-buy"),
    ]


# ═══════════════════════════════════════════════════════════════════════
# GIVEN steps
# ═══════════════════════════════════════════════════════════════════════


@given("the Buyer Agent owns tasks of several types, statuses and update times")
def given_seeded_tasks(ctx: dict) -> None:
    """Seed the six tasks under the caller's own principal, keyed by their step id.

    Through the env-bound factories, so on e2e_rest the rows land in the live server's
    database. Every task has the caller's principal and selected account.
    """
    account = ctx["env"].setup_default_account()
    ctx["task_query"] = {"account": {"account_id": account.account_id}}
    context = ContextFactory(principal=ctx["principal"])
    seeded: dict[str, _SeededTask] = {}
    for task in _seed_table(datetime.now(UTC)):
        step = WorkflowStepFactory.for_account(
            account,
            context=context,
            tool_name=task.tool_name,
            status=task.stored_status,
            created_at=task.created_at,
            completed_at=task.completed_at,
        )
        seeded[str(step.step_id)] = task
    ctx["seeded_tasks"] = seeded


#: The scenario's name for a filter -> its singular and plural spellings in ``filters``.
_FILTER_FIELDS = {
    "task type": ("task_type", "task_types"),
    "task status": ("status", "statuses"),
    "protocol": ("protocol", "protocols"),
}


@given(parsers.re(r"the (?P<dimension>task type|task status|protocol) filter is (?P<value>.+)"))
def given_task_filter(ctx: dict, dimension: str, value: str) -> None:
    """Put one filter on the query, in the spelling the Examples value names.

    ``omitted`` sends no filter, ``empty array`` the plural with no members, ``a+b`` the
    plural with those members, and anything else the singular -- including values the
    enum does not hold, which is what the refusal rows send.
    """
    if value == "omitted":
        return
    singular, plural = _FILTER_FIELDS[dimension]
    filters = ctx.setdefault("task_query", {}).setdefault("filters", {})
    if value == "empty array":
        filters[plural] = []
    elif "+" in value:
        filters[plural] = value.split("+")
    else:
        filters[singular] = value


@given(parsers.re(r"the task list sort (?P<member>field|direction) is (?P<value>.+)"))
def given_task_sort(ctx: dict, member: str, value: str) -> None:
    """Put ``sort.field`` or ``sort.direction`` on the query; ``omitted`` sends neither."""
    if value != "omitted":
        ctx.setdefault("task_query", {}).setdefault("sort", {})[member] = value


# ═══════════════════════════════════════════════════════════════════════
# WHEN step
# ═══════════════════════════════════════════════════════════════════════


@when("the Buyer Agent queries the task list")
def when_query_task_list(ctx: dict) -> None:
    """Send list_tasks with the query the Givens built, on the scenario's transport."""
    dispatch_via_client(ctx, "list_tasks", dict(ctx.get("task_query", {})))


# ═══════════════════════════════════════════════════════════════════════
# THEN outcomes -- reached through then_result_should_be (uc002_create_media_buy.py)
# ═══════════════════════════════════════════════════════════════════════

#: The wire field a ``filters`` dimension is read back from. The pin names the filter
#: ``protocol`` and the task item ``domain``; both are the AdCP protocol.
_WIRE_FIELD = {"task_type": "task_type", "status": "status", "protocol": "domain"}


def is_task_query_outcome(outcome: str) -> bool:
    """Whether *outcome* is one of the list_tasks outcomes this module grades.

    A refusal row is not: it is written ``error <CODE> <recovery> on <field>`` and graded by
    the shared structured-error grammar like every other UC-002 refusal.
    """
    return outcome.startswith("tasks ")


def assert_task_query_outcome(ctx: dict, outcome: str) -> None:
    """Grade a list_tasks outcome. The grammar, each against the seeded tasks:

    * ``tasks with <dimension> <v1>[, <v2>...] only`` -- exactly the seeded tasks whose
      <dimension> is one of the values, no others;
    * ``tasks of every <dimension>`` -- every seeded task, the filter having narrowed nothing;
    * ``tasks sorted by <field> <asc|desc>`` -- every seeded task, ordered by <field>.

    An outcome outside it raises rather than passing ungraded.
    """
    words = outcome.split()
    seeded: dict[str, _SeededTask] = ctx["seeded_tasks"]
    if outcome.startswith("tasks with ") and outcome.endswith(" only"):
        dimension = words[2]
        wanted = {value.strip() for value in " ".join(words[3:-1]).split(",")}
        _assert_listed(ctx, {step_id for step_id, task in seeded.items() if getattr(task, dimension) in wanted})
    elif outcome.startswith("tasks of every "):
        _assert_listed(ctx, set(seeded))
    elif outcome.startswith("tasks sorted by "):
        field, direction = words[3], words[4]
        listed = _assert_listed(ctx, set(seeded))
        keys = [seeded[step_id].sort_key(field) for step_id in listed]
        assert keys == sorted(keys, reverse=direction == "desc"), (
            f"tasks are not in {field} {direction} order: {list(zip(listed, keys, strict=True))}"
        )
    else:
        raise ValueError(f"Unknown task query outcome: {outcome!r}")


def _assert_listed(ctx: dict, expected_ids: set[str]) -> list[str]:
    """Assert the wire lists exactly *expected_ids*, each as seeded; return the wire order.

    Each listed task's task_type, status and domain must be the pin's value for the seeded
    task, and ``query_summary.total_matching`` must count the same set.
    """
    seeded: dict[str, _SeededTask] = ctx["seeded_tasks"]
    tasks = wire_field(ctx, "tasks")
    listed = [task["task_id"] for task in tasks]
    assert len(listed) == len(set(listed)), f"a task is listed twice: {listed}"
    assert set(listed) == expected_ids, (
        f"listed {sorted(listed)}, expected {sorted(expected_ids)}; "
        f"unexpected {sorted(set(listed) - expected_ids)}, missing {sorted(expected_ids - set(listed))}"
    )
    for task in tasks:
        expected = seeded[task["task_id"]]
        actual = {dimension: task.get(field) for dimension, field in _WIRE_FIELD.items()}
        assert actual == {dimension: getattr(expected, dimension) for dimension in _WIRE_FIELD}, (
            f"task {task['task_id']} reads {actual} on the wire, seeded as {expected}"
        )
    total = wire_field(ctx, "query_summary.total_matching")
    assert total == len(expected_ids), f"query_summary.total_matching is {total}, expected {len(expected_ids)}"
    return listed


# ═══════════════════════════════════════════════════════════════════════
# get_task_status history: write-only webhook secrets (#2688)
# local-uc002-task-history-write-only.feature
# ═══════════════════════════════════════════════════════════════════════


@given(
    parsers.parse(
        "the Buyer Agent owns a {tool} task whose stored {document} holds a {registration} "
        "with a token and a credential"
    )
)
def given_task_with_webhook_secrets(ctx: dict, tool: str, document: str, registration: str) -> None:
    """Seed one completed task of the caller's own whose request or response stores the registration.

    Completed, so both exchanges carry a timestamp and the history lists the response too.
    The stored documents are the admin step review scenarios' own, so both readers of a
    stored step are graded against the same payloads.
    """
    request_data, response_data = stored_webhook_documents(document, registration)
    now = datetime.now(UTC)
    account = ctx["env"].setup_default_account()
    ctx["history_account_id"] = account.account_id
    step = WorkflowStepFactory.for_account(
        account,
        context=ContextFactory(principal=ctx["principal"]),
        tool_name=tool,
        status="completed",
        created_at=now - timedelta(minutes=10),
        completed_at=now,
        request_data=request_data,
        response_data=response_data,
    )
    ctx["history_task_id"] = str(step.step_id)


@when("the Buyer Agent reads that task with include_history true")
def when_read_task_history(ctx: dict) -> None:
    """Send get_task_status for the seeded task with include_history, on the scenario's transport."""
    dispatch_via_client(
        ctx,
        "get_task_status",
        {
            "task_id": ctx["history_task_id"],
            "account": {"account_id": ctx["history_account_id"]},
            "include_history": True,
        },
    )


@then(parsers.parse("the task history shows the {registration} url the task stores"))
def then_history_shows_url(ctx: dict, registration: str) -> None:
    """The stored payload reached the history: the registration's url is in it."""
    history = json.dumps(wire_field(ctx, "history"))
    assert webhook_url(registration) in history, f"the task history does not show the {registration} url: {history}"


@then(parsers.parse("the task history shows neither the token nor the credential of the {registration}"))
def then_history_hides_webhook_secrets(ctx: dict, registration: str) -> None:
    """Neither secret of the registration appears anywhere in the history on the wire."""
    history = json.dumps(wire_field(ctx, "history"))
    shown = sorted(
        name for name, value in (("token", WEBHOOK_TOKEN), ("credentials", WEBHOOK_CREDENTIAL)) if value in history
    )
    assert shown == [], f"the task history shows the {registration} secrets {shown}: {history}"


@then("the sandbox buy is submitted with a workflow task ID")
def then_sandbox_buy_submitted(ctx: dict) -> None:
    assert wire_field(ctx, "status") == "submitted"
    task_id = wire_field(ctx, "task_id")
    assert isinstance(task_id, str) and task_id.strip()
    for field in ("media_buy_id", "packages", "confirmed_at", "revision"):
        wire_absent(ctx, field)
    ctx["submitted_review_id"] = task_id


@when("the buyer polls that task and lists submitted tasks for the same sandbox account")
def when_reconcile_sandbox_task(ctx: dict) -> None:
    task_id = ctx["submitted_review_id"]
    account = {"account_id": ctx["selected_account_id"]}
    detail = {key: ctx[key] for key in ("env", "client", "transport")}
    listing = detail.copy()
    dispatch_via_client(detail, "get_task_status", {"task_id": task_id, "account": account})
    dispatch_via_client(listing, "list_tasks", {"account": account, "filters": {"status": "submitted"}})
    ctx["review_detail"] = detail
    ctx["review_listing"] = listing


@then("the polled and listed tasks identify the same submitted buy review")
def then_sandbox_review_task_matches(ctx: dict) -> None:
    task_id = ctx["submitted_review_id"]
    detail = ctx["review_detail"]
    assert wire_field(detail, "task_id") == task_id
    assert wire_field(detail, "task_type") == "create_media_buy"
    assert wire_field(detail, "status") == "submitted"
    assert wire_field(detail, "context_id") == ctx["env"].approval_context_id(
        task_id, ctx["principal"].principal_id, ctx["selected_account_id"]
    )
    matches = [task for task in wire_field(ctx["review_listing"], "tasks") if task["task_id"] == task_id]
    assert len(matches) == 1
    assert matches[0]["status"] == "submitted"
    assert matches[0]["task_type"] == "create_media_buy"
