"""Standalone workflow operations must not borrow a caller's transaction.

This is a PostgreSQL session-lifetime contract, with no wire surface: the same
long-lived manager is called between a caller's uncommitted write and commit or
rollback. Independent connections observe which transaction actually owns the
write. BDD cannot select a server thread or place this interleaving inside a unit.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.core.context_manager import ContextManager
from src.core.database.models import Context
from src.core.database.repositories.uow import WorkflowUoW
from tests.factories import PrincipalFactory, TenantFactory
from tests.factories.workflow import ContextFactory
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

TENANT_ID = "context-session-lifetime"
PRINCIPAL_ID = "context-session-principal"


@pytest.fixture
def context_env(integration_db):
    with BareIntegrationEnv(tenant_id=TENANT_ID) as env:
        tenant = TenantFactory(tenant_id=TENANT_ID)
        principal = PrincipalFactory(tenant=tenant, principal_id=PRINCIPAL_ID)
        existing = ContextFactory(principal=principal)
        env.get_session()
        yield env, existing.context_id


def _uncommitted_context(unit: WorkflowUoW) -> str:
    assert unit.workflows is not None
    context = unit.workflows.create_context(principal_id=PRINCIPAL_ID)
    # A real repository query autoflushes the row without ending its transaction.
    unit.workflows.count_by_tenant()
    return context.context_id


def test_standalone_writes_do_not_commit_two_successive_caller_transactions(context_env):
    env, _ = context_env
    manager = ContextManager()
    standalone_ids = []

    for _ in range(2):
        with WorkflowUoW(TENANT_ID, dry_run=True) as caller:
            uncommitted_id = _uncommitted_context(caller)
            standalone = manager.create_context(TENANT_ID, PRINCIPAL_ID)
            standalone_ids.append(standalone.context_id)
            assert env.get_one(Context, context_id=uncommitted_id) is None, (
                "the standalone workflow write committed the caller's uncommitted row"
            )
        assert env.get_one(Context, context_id=uncommitted_id) is None

    assert {row.context_id for row in env.query(Context)}.issuperset(standalone_ids)


def test_standalone_reads_do_not_see_or_rollback_two_successive_caller_transactions(context_env):
    env, _ = context_env
    manager = ContextManager()

    for _ in range(2):
        with WorkflowUoW(TENANT_ID) as caller:
            uncommitted_id = _uncommitted_context(caller)
            assert manager.get_context(uncommitted_id) is None, (
                "a standalone reader borrowed the caller's uncommitted transaction"
            )
        assert env.get_one(Context, context_id=uncommitted_id) is not None, (
            "closing the standalone read rolled back the caller's write"
        )


def test_one_manager_preserves_an_open_caller_unit_across_two_threads(context_env):
    env, existing_id = context_env
    manager = ContextManager()
    read_finished = threading.Event()
    standalone_finished = threading.Event()

    def caller_transaction() -> str:
        try:
            with WorkflowUoW(TENANT_ID) as caller:
                uncommitted_id = _uncommitted_context(caller)
                context = manager.get_context(existing_id)
                assert context is not None
                read_finished.set()
                assert standalone_finished.wait(30), "standalone workflow write did not finish"
            return uncommitted_id
        finally:
            read_finished.set()

    with ThreadPoolExecutor(max_workers=2) as threads:
        caller = threads.submit(caller_transaction)
        assert read_finished.wait(30), "caller did not reach the workflow read"
        try:
            standalone = threads.submit(manager.create_context, TENANT_ID, PRINCIPAL_ID).result(timeout=30)
        finally:
            standalone_finished.set()
        caller_id = caller.result(timeout=30)

    assert env.get_one(Context, context_id=caller_id) is not None, (
        "sharing the manager across threads discarded the first thread's uncommitted row"
    )
    assert env.get_one(Context, context_id=standalone.context_id) is not None
