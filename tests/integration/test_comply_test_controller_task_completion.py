"""comply_test_controller ``force_task_completion``, against a real database.

Spec: AdCP docs/building/by-layer/L3/comply-test-controller.mdx at the pinned version,
§ force_task_completion: the source state must be submitted, working or input-required;
``NOT_FOUND`` for a task the caller does not own; an identical replay reports completed to
completed; a terminal task otherwise refuses with ``INVALID_TRANSITION``; a result that does
not match the task's completion branch is ``INVALID_PARAMS``. Graded by
create_media_buy_async_lifecycle.yaml and get_products_async.yaml (complete_*_task steps),
once a ``force_*_arm`` scenario opens the task they complete.

The task is read back through ``get_task_status``, the read a buyer polls.
"""

from __future__ import annotations

import pytest

from tests.harness.comply_test_controller import ComplyTestControllerEnv

pytestmark = pytest.mark.requires_db

#: create_media_buy_async_lifecycle.yaml's complete_async_media_buy_task result.
_MEDIA_BUY_RESULT = {
    "media_buy_id": "mb_async_media_buy_lifecycle_q3",
    "media_buy_status": "pending_creatives",
    "confirmed_at": "2026-08-15T12:00:00Z",
    "revision": 1,
    "currency": "USD",
    "packages": [
        {
            "package_id": "pkg_async_media_buy_lifecycle_q3",
            "product_id": "async_lifecycle_video_q3",
            "budget": 30000,
            "pricing_option_id": "async_lifecycle_cpm",
            "paused": False,
        }
    ],
    "context": {"correlation_id": "create_media_buy_async_lifecycle--terminal_result"},
}


def _complete(env: ComplyTestControllerEnv, task_id: str, result: dict | None = None, **kwargs):
    return env.call_impl("force_task_completion", {"task_id": task_id, "result": result or _MEDIA_BUY_RESULT}, **kwargs)


@pytest.mark.parametrize(
    ("stored", "spec_state"),
    [("pending", "submitted"), ("in_progress", "working"), ("requires_approval", "input-required")],
)
def test_an_open_task_is_completed_with_the_result_get_task_status_serves(
    integration_db, stored: str, spec_state: str
) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task(status=stored)
        result = _complete(env, task_id)
        polled = env.polled_task(task_id)
    assert result.success is True
    assert (result.previous_state, result.current_state) == (spec_state, "completed")
    assert polled.status.value == "completed"
    assert polled.result == _MEDIA_BUY_RESULT


def test_an_identical_replay_reports_completed_to_completed(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task()
        _complete(env, task_id)
        replay = _complete(env, task_id)
    assert replay.success is True
    assert (replay.previous_state, replay.current_state) == ("completed", "completed")


def test_a_terminal_task_is_never_overwritten(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task()
        _complete(env, task_id)
        diverged = _complete(env, task_id, {**_MEDIA_BUY_RESULT, "media_buy_id": "mb_other"})
        failed_id = env.open_task(status="failed")
        on_failed = _complete(env, failed_id)
        stored = env.task_row(task_id)
        failed_stored = env.task_row(failed_id)
    assert (diverged.success, diverged.error, diverged.current_state) == (False, "INVALID_TRANSITION", "completed")
    assert (on_failed.success, on_failed.error, on_failed.current_state) == (False, "INVALID_TRANSITION", "failed")
    assert stored == ("completed", _MEDIA_BUY_RESULT)
    assert failed_stored[0] == "failed"


def test_another_principals_task_is_not_found_and_untouched(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        theirs = env.open_task(principal_id="ctc_other_buyer")
        result = _complete(env, theirs)
        unknown = _complete(env, "task_never_opened")
        stored = env.task_row(theirs)
    assert (result.success, result.error) == (False, "NOT_FOUND")
    assert (unknown.success, unknown.error) == (False, "NOT_FOUND")
    assert stored == ("pending", None)


def test_a_task_opened_for_another_account_is_not_found_and_untouched(integration_db) -> None:
    """The step records only the principal: the account comes from the request that opened it.

    The caller holds a sandbox and a live account; a task its live account opened, and one
    whose request names no account, are not the targeted sandbox account's to complete.
    """
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=True)
        env.setup_caller(sandbox=False)
        live_id = env.open_task(account_id=env.caller_account_id(False))
        unowned_id = env.open_task(account_id=None)
        live = _complete(env, live_id)
        unowned = _complete(env, unowned_id)
        live_stored = env.task_row(live_id)
        unowned_stored = env.task_row(unowned_id)
    assert (live.success, live.error) == (False, "NOT_FOUND")
    assert (unowned.success, unowned.error) == (False, "NOT_FOUND")
    assert live_stored == ("pending", None)
    assert unowned_stored == ("pending", None)


def test_a_result_off_the_tasks_completion_branch_is_invalid_params(integration_db) -> None:
    """A get_products completion for a create_media_buy task; a sync_creatives task, which has no branch."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task()
        incomplete = _complete(env, task_id, {"products": []})
        sync_id = env.open_task(tool_name="sync_creatives")
        unsupported = _complete(env, sync_id)
        stored = env.task_row(task_id)
        sync_stored = env.task_row(sync_id)
    assert (incomplete.success, incomplete.error) == (False, "INVALID_PARAMS")
    assert (unsupported.success, unsupported.error) == (False, "INVALID_PARAMS")
    assert "sync_creatives" in unsupported.error_detail
    assert stored == ("pending", None)
    assert sync_stored == ("pending", None)


def test_a_refused_request_leaves_the_task_open(integration_db) -> None:
    """The gate runs first: a live account, or the bare ``{sandbox: true}`` assertion, writes nothing."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=True)
        task_id = env.open_task()
        bare = _complete(env, task_id, account={"sandbox": True})
        env.setup_caller(sandbox=False)
        live = _complete(env, task_id, account={"account_id": env.caller_account_id(False), "sandbox": True})
        stored = env.task_row(task_id)
    assert (bare.success, bare.error) == (False, "FORBIDDEN")
    assert (live.success, live.error) == (False, "FORBIDDEN")
    assert stored == ("pending", None)


def test_resolved_discovery_account_owns_a_forced_task_without_a_body_account(integration_db):
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task(tool_name="get_products", request_data={})
        payload = {"status": "completed", "products": [], "cache_scope": "account"}
        assert _complete(env, task_id, payload).success
        assert env.task_row(task_id) == ("completed", payload)


@pytest.mark.parametrize("invalid", [{"products": []}, {"foo": 1}, _MEDIA_BUY_RESULT])
def test_discovery_rejects_incomplete_or_unrelated_results(integration_db, invalid):
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        task_id = env.open_task(tool_name="get_products")
        response = _complete(env, task_id, invalid)
        assert (response.success, response.error) == (False, "INVALID_PARAMS")
        assert env.task_row(task_id) == ("pending", None)


def test_registered_webhook_receives_the_submitted_result_once_on_replay(integration_db):
    import json

    from src.core.context_manager import get_context_manager
    from tests.harness._mixins import LocalOriginMixin

    class Receiver(LocalOriginMixin, ComplyTestControllerEnv):
        pass

    with Receiver() as env:
        env.setup_caller()
        env.set_http_status(200)
        task_id = env.open_task(
            request_data={"push_notification_config": {"url": env.webhook_url, "operation_id": "op_task_completion"}}
        )
        get_context_manager().link_workflow_to_object(
            task_id, "media_buy", _MEDIA_BUY_RESULT["media_buy_id"], action="create_media_buy", tenant_id=env._tenant_id
        )
        assert _complete(env, task_id).success
        assert env.delivery_attempts == 1
        assert _complete(env, task_id).success
        assert env.delivery_attempts == 1
        assert json.loads(env.delivered_requests[0].body)["result"] == _MEDIA_BUY_RESULT
