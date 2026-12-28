"""comply_test_controller slice 3b: force_get_products_arm and force_upstream_unavailable, against a real database.

Integration, for the reason ``test_comply_test_controller_seeding.py`` gives: the controller
has no registry row in the test process, so no transport reaches it. Each scenario is shown
to register nothing when the gate refuses it, and to shape the targeted sandbox account's
next ``get_products`` when admitted. ``get_products`` is called through its implementation
with the identity the resolver would build for that account; the stale-cache answer itself
is graded in ``tests/unit/test_sandbox_directives.py``.

Spec: AdCP ``comply-test-controller.mdx`` at the pinned version; storyboards
``get_products_async.yaml``, ``get_products_rejected.yaml``, ``stale-response-advisory.yaml``.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.harness.comply_test_controller import ComplyTestControllerEnv

pytestmark = pytest.mark.requires_db

_REASON = "The requested budget is below the minimum for this inventory."
_TASK_ID = "task_async_products_acme_q3"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch):
    """Each test starts with no directives and no storyboard scope: both live in the process."""
    from src.compliance_testing import seeding
    from src.compliance_testing.scenarios import _base
    from src.compliance_testing.scenarios import directives as directive_scenarios
    from src.core import sandbox_directives
    from src.core.tools import products

    scopes = seeding.SeedScopes()
    monkeypatch.setattr(seeding, "SEED_SCOPES", scopes)
    monkeypatch.setattr(_base, "SEED_SCOPES", scopes)
    store = sandbox_directives.SandboxDirectives()
    for module in (sandbox_directives, products, directive_scenarios):
        monkeypatch.setattr(module, "SANDBOX_DIRECTIVES", store)
    return store


def _account(env: ComplyTestControllerEnv, *, sandbox: bool = True):
    """The caller with its account resolved, as the resolver hands it to get_products."""
    from adcp.types import AccountReferenceById

    from src.core.resolved_identity import with_account

    return with_account(env.identity, AccountReferenceById(account_id=env.caller_account_id(sandbox)))


def _brief():
    from src.core.schemas import GetProductsRequest

    return GetProductsRequest(buying_mode="brief", brief="Curate display inventory for a fall trail campaign.")


def _get_products(identity):
    from src.core.tools.products import _get_products_impl

    return asyncio.run(_get_products_impl(req=_brief(), identity=identity))


def _nothing_pending(store, env: ComplyTestControllerEnv) -> bool:
    return store.take_get_products(_brief(), _account(env)) is None


_FORCES = {
    "force_get_products_arm": {"arm": "rejected", "reason": _REASON},
    "force_upstream_unavailable": {"tool": "get_products", "upstream_name": "inventory-service"},
}


@pytest.mark.parametrize("scenario", sorted(_FORCES))
def test_a_force_naming_a_live_account_registers_nothing(integration_db, _fresh_state, scenario: str) -> None:
    """The caller holds a sandbox account and a live one and names the live one: FORBIDDEN, no directive."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=True)
        env.setup_caller(sandbox=False)
        result = env.call_impl(
            scenario, _FORCES[scenario], account={"account_id": env.caller_account_id(False), "sandbox": True}
        )
        nothing = _nothing_pending(_fresh_state, env)
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert nothing is True


def test_a_bare_assertion_cannot_force_an_arm(integration_db, _fresh_state) -> None:
    """force_get_products_arm takes an account, so ``{sandbox: true}`` alone writes nothing (slice 1's rule)."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("force_get_products_arm", _FORCES["force_get_products_arm"], account={"sandbox": True})
        nothing = _nothing_pending(_fresh_state, env)
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert nothing is True


def test_a_bare_assertion_outage_reaches_only_the_callers_sandbox_account(integration_db, _fresh_state) -> None:
    """force_upstream_unavailable has no account in its signature: a bare assertion registers it for the principal.

    The caller holds a sandbox account and a live one. Neither the live account nor an
    account-less call consumes the outage; the sandbox account's next get_products does.
    """
    from src.core.sandbox_directives import UpstreamOutage

    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=True)
        env.setup_caller(sandbox=False)
        result = env.call_impl(
            "force_upstream_unavailable",
            {"tool": "get_products", "upstream_name": "inventory-service", "cache_age_seconds": 60},
            account={"sandbox": True},
        )
        on_live = _fresh_state.take_get_products(_brief(), _account(env, sandbox=False))
        account_less = _fresh_state.take_get_products(_brief(), env.identity)
        on_sandbox = _fresh_state.take_get_products(_brief(), _account(env))
    assert result.success is True
    assert (on_live, account_less) == (None, None)
    assert on_sandbox == UpstreamOutage(upstream_name="inventory-service", cache_age_seconds=60)


def test_a_bare_assertion_outage_from_a_caller_with_no_sandbox_account_is_refused(integration_db, _fresh_state) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=False)
        result = env.call_impl(
            "force_upstream_unavailable", _FORCES["force_upstream_unavailable"], account={"sandbox": True}
        )
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert _fresh_state._caller_outages == {}


def test_the_rejected_arm_shapes_the_next_brief_once(integration_db, _fresh_state) -> None:
    from src.core.schemas import GetProductsRejected

    suggestions = ["Increase the campaign budget."]
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        forced = env.call_impl(
            "force_get_products_arm", {"arm": "rejected", "reason": _REASON, "suggestions": suggestions}
        )
        answered = _get_products(_account(env))
        nothing = _nothing_pending(_fresh_state, env)
    assert forced.success is True
    assert (forced.forced.arm.value, forced.forced.reason) == ("rejected", _REASON)
    assert isinstance(answered, GetProductsRejected)
    assert (answered.reason, [str(s) for s in answered.suggestions]) == (_REASON, suggestions)
    assert nothing is True


def test_the_submitted_arm_opens_a_task_the_task_tools_report(integration_db, _fresh_state) -> None:
    from src.core.schemas import GetProductsSubmitted, GetTaskStatusRequest, ListTasksRequest
    from src.core.tools.task_management import _get_task_status_impl, _list_tasks_impl

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        forced = env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        answered = _get_products(_account(env))
        status = asyncio.run(_get_task_status_impl(req=GetTaskStatusRequest(task_id=_TASK_ID), identity=_account(env)))
        listed = asyncio.run(
            _list_tasks_impl(
                req=ListTasksRequest(filters={"task_ids": [_TASK_ID], "task_type": "get_products"}),
                identity=_account(env),
            )
        )
    assert (forced.success, forced.forced.task_id) == (True, _TASK_ID)
    assert isinstance(answered, GetProductsSubmitted)
    assert answered.task_id == _TASK_ID
    assert (status.task_type, status.protocol, status.status) == ("get_products", "media-buy", "submitted")
    assert [task.task_id for task in listed.tasks] == [_TASK_ID]


def test_a_rerun_reuses_its_own_task_id(integration_db, _fresh_state) -> None:
    """The runner forces the same id once per protocol: the caller's previous get_products task gives way."""
    from src.core.schemas import GetProductsSubmitted

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        _get_products(_account(env))
        again = env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        answered = _get_products(_account(env))
    assert again.success is True
    assert isinstance(answered, GetProductsSubmitted)


def test_a_task_id_another_task_holds_is_refused(integration_db, _fresh_state) -> None:
    from tests.factories import ContextFactory, WorkflowStepFactory

    with ComplyTestControllerEnv() as env:
        tenant = env.setup_caller()
        _, other = env.setup_party(tenant.tenant_id, "someone_else")
        WorkflowStepFactory(step_id=_TASK_ID, context=ContextFactory(principal=other), tool_name="get_products")
        result = env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        nothing = _nothing_pending(_fresh_state, env)
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert nothing is True


def test_an_upstream_outage_is_registered_for_get_products(integration_db, _fresh_state) -> None:
    from src.core.sandbox_directives import UpstreamOutage

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl(
            "force_upstream_unavailable",
            {"tool": "get_products", "upstream_name": "inventory-service", "cache_age_seconds": 60},
        )
        pending = _fresh_state.take_get_products(_brief(), _account(env))
    assert result.success is True
    assert pending == UpstreamOutage(upstream_name="inventory-service", cache_age_seconds=60)


def test_an_outage_for_another_tool_is_refused(integration_db, _fresh_state) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("force_upstream_unavailable", {"tool": "build_creative"})
        nothing = _nothing_pending(_fresh_state, env)
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert nothing is True


def test_a_forced_task_records_the_request_account_for_completion(integration_db, _fresh_state) -> None:
    """force_task_completion resolves the task's account from ``request_data["account"]``, as a real dump carries it."""
    from src.core.database.repositories.uow import WorkflowUoW
    from src.core.schemas import GetProductsRequest
    from src.core.tools.products import _get_products_impl

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        identity = _account(env)
        req = GetProductsRequest(
            buying_mode="brief", brief="Curate display inventory.", account={"account_id": env.caller_account_id(True)}
        )
        asyncio.run(_get_products_impl(req=req, identity=identity))
        with WorkflowUoW(env.identity.tenant_id) as uow:
            assert uow.workflows is not None
            step = uow.workflows.get_by_step_id(_TASK_ID, principal_id=env.identity.principal_id)
            assert step is not None
            stored = dict(step.request_data)
    assert stored["account"] == {"account_id": env.caller_account_id(True)}
    assert stored["sandbox_account_id"] == env.caller_account_id(True)


def test_another_sandbox_accounts_task_is_not_reused(integration_db, _fresh_state) -> None:
    """The same principal's get_products task under another sandbox account keeps its id."""
    from tests.factories.account import seed_default_account

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        _get_products(_account(env))
        seed_default_account(
            env.identity.tenant_id,
            env.identity.principal_id,
            account_id="acct_second_sandbox",
            natural_key=("second.example", env.CALLER_OPERATOR, True),
        )
        result = env.call_impl(
            "force_get_products_arm",
            {"arm": "submitted", "task_id": _TASK_ID},
            account={"account_id": "acct_second_sandbox", "sandbox": True},
        )
    assert (result.success, result.error) == (False, "INVALID_PARAMS")


def test_a_task_id_another_tenant_holds_is_refused(integration_db, _fresh_state) -> None:
    """Step ids are unique across tenants, so the force is refused rather than failing get_products later."""
    from tests.factories import ContextFactory, WorkflowStepFactory

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        _, elsewhere = env.setup_party("other_tenant", "other_runner")
        WorkflowStepFactory(step_id=_TASK_ID, context=ContextFactory(principal=elsewhere), tool_name="get_products")
        result = env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID})
        nothing = _nothing_pending(_fresh_state, env)
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert nothing is True


def test_a_live_sibling_cannot_count_list_or_poll_sandbox_tasks(integration_db, _fresh_state):
    from src.core.exceptions import AdCPTaskNotFoundError
    from src.core.schemas import GetTaskStatusRequest, ListTasksRequest
    from src.core.tools.task_management import _get_task_status_impl, _list_tasks_impl

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        env.setup_caller(sandbox=False)
        assert env.call_impl("force_get_products_arm", {"arm": "submitted", "task_id": _TASK_ID}).success
        assert _get_products(_account(env)).task_id == _TASK_ID
        for identity in (_account(env, sandbox=False), env.identity):
            result = asyncio.run(
                _list_tasks_impl(req=ListTasksRequest(filters={"task_ids": [_TASK_ID]}), identity=identity)
            )
            assert result.tasks == []
            assert result.query_summary.total_matching == result.pagination.total_count == 0
            with pytest.raises(AdCPTaskNotFoundError):
                asyncio.run(_get_task_status_impl(req=GetTaskStatusRequest(task_id=_TASK_ID), identity=identity))
