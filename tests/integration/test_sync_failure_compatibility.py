"""The session-based sync guard remains usable by services awaiting UoW migration.

This is a transaction/helper contract with no transport: a real failed flush must
release the caller's aborted transaction before the failure's own UoW writes.
"""

import pytest
from sqlalchemy.exc import IntegrityError

from src.core.database.repositories.sync_job import SyncJobRepository
from src.services.sync_jobs import SyncFailed, recording_failure
from tests.factories import SyncJobFactory, TenantFactory
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_legacy_guard_records_failure_after_the_callers_flush_is_rejected(integration_db):
    with IntegrationEnv() as env:
        tenant = TenantFactory()
        job = SyncJobFactory(tenant=tenant)
        tenant_id, sync_id = tenant.tenant_id, job.sync_id

        with pytest.raises(SyncFailed) as raised:
            with recording_failure(env.get_session(), job, "Legacy orders sync failed"):
                # A duplicate primary key makes PostgreSQL reject the flush and
                # leaves the caller's Session unusable until it is rolled back.
                SyncJobFactory(tenant=tenant, sync_id=sync_id)

        assert isinstance(raised.value.__cause__, IntegrityError)
        assert raised.value.sync_id == sync_id
        # Query through the original caller's session too: without the legacy
        # guard's rollback this would raise PendingRollbackError.
        recorded = SyncJobRepository(env.get_session(), tenant_id).get(sync_id)
        assert recorded is not None
        assert recorded.status == "failed"
        assert recorded.error_message == raised.value.operator_message
        assert recorded.completed_at is not None
