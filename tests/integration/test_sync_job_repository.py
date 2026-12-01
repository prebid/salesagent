"""Integration tests for SyncJobRepository against real PostgreSQL.

The subject is a repository contract -- which job is a tenant's latest of one type, and which
is its latest completed one -- which no wire carries, so BDD cannot reach it. Each test seeds
a newer job the read must not return, so dropping the tenant, type or status filter, or the
ordering, fails one of them.
"""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.repositories.sync_job import SyncJobRepository
from tests.factories import SyncJobFactory, TenantFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class TestLatest:
    def test_the_tenants_newest_job_of_the_type_comes_back(self, factory_session):
        tenant = TenantFactory()
        now = datetime.now(UTC)
        SyncJobFactory(tenant=tenant, started_at=now - timedelta(hours=2))
        newest = SyncJobFactory(tenant=tenant, started_at=now - timedelta(hours=1))
        SyncJobFactory(tenant=tenant, sync_type="order_approval", started_at=now)  # another type
        SyncJobFactory(started_at=now)  # another tenant's newer job

        assert SyncJobRepository(factory_session, tenant.tenant_id).latest("inventory").sync_id == newest.sync_id

    def test_a_tenant_with_no_job_has_none(self, factory_session):
        SyncJobFactory()  # another tenant's

        assert SyncJobRepository(factory_session, TenantFactory().tenant_id).latest("inventory") is None


def _completed(minutes_ago: int, *, ran_for: int = 5, status: str = "completed", **kwargs):
    """A job that finished *minutes_ago*, having run *ran_for* minutes, in *status*."""
    finished = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return SyncJobFactory(
        status=status, started_at=finished - timedelta(minutes=ran_for), completed_at=finished, **kwargs
    )


class TestLatestCompleted:
    def test_the_job_that_completed_last_comes_back_not_the_one_that_started_last(self, factory_session):
        tenant = TenantFactory()
        # Two jobs that overlap: the one that started first completed last.
        last_to_complete = _completed(60, ran_for=120, tenant=tenant)
        _completed(90, ran_for=30, tenant=tenant)  # started later, completed earlier
        SyncJobFactory(tenant=tenant)  # running: started a moment ago, not completed
        _completed(10, tenant=tenant, status="failed")  # finished later, but failed
        _completed(5, tenant=tenant, sync_type="orders")  # another type
        _completed(1)  # another tenant's

        found = SyncJobRepository(factory_session, tenant.tenant_id).latest_completed("inventory")

        assert found.sync_id == last_to_complete.sync_id

    def test_a_completed_job_with_no_completion_time_comes_after_one_with_it(self, factory_session):
        tenant = TenantFactory()
        timed = _completed(60, tenant=tenant)
        SyncJobFactory(tenant=tenant, status="completed")  # started a moment ago; completed_at is NULL

        found = SyncJobRepository(factory_session, tenant.tenant_id).latest_completed("inventory")

        assert found.sync_id == timed.sync_id

    def test_a_tenant_with_no_completed_job_has_none(self, factory_session):
        tenant = TenantFactory()
        SyncJobFactory(tenant=tenant)  # running
        _completed(1)  # another tenant's

        assert SyncJobRepository(factory_session, tenant.tenant_id).latest_completed("inventory") is None
