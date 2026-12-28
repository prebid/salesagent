"""``scripts/ops/check_tenants.py`` reports each tenant's own latest sync.

An ops script has no transport a BDD scenario could drive, and its output is the behavior: it
is run against a real database and its printed report is read.
"""

from datetime import UTC, datetime, timedelta

import pytest

from scripts.ops.check_tenants import check_all_tenants
from tests.factories import SyncJobFactory, TenantFactory
from tests.harness._base import BareIntegrationEnv

pytestmark = pytest.mark.requires_db


def _latest_sync_report(printed: str) -> dict[str, str]:
    """The "Latest Sync Status" section, as ``{tenant name: status}``."""
    section = printed.split("Latest Sync Status:", 1)[1]
    statuses: dict[str, str] = {}
    name = None
    for line in section.splitlines():
        if line and not line.startswith(" ") and line.endswith(":"):
            name = line[:-1]
        elif line.strip().startswith("Status:") and name is not None:
            statuses[name] = line.split("Status:", 1)[1].strip()
    return statuses


def test_each_tenant_is_reported_with_its_own_latest_sync(integration_db, capsys):
    now = datetime.now(UTC)
    with BareIntegrationEnv(tenant_id="check_a", principal_id="p_check") as env:
        first = TenantFactory(tenant_id="check_a", name="Check Tenant A")
        second = TenantFactory(tenant_id="check_b", name="Check Tenant B")
        SyncJobFactory(tenant=first, status="failed", started_at=now - timedelta(hours=5))
        SyncJobFactory(tenant=first, status="completed", started_at=now - timedelta(hours=3))
        SyncJobFactory(tenant=second, status="completed", started_at=now - timedelta(hours=2))
        SyncJobFactory(tenant=second, status="failed", started_at=now - timedelta(hours=1))
        env.get_session()

        check_all_tenants()

    report = _latest_sync_report(capsys.readouterr().out)
    assert report == {"Check Tenant A": "completed", "Check Tenant B": "failed"}
