"""Detailed status is an internal diagnostic, with no route of its own.

The operator pages are separately graded on both real admin legs by BDD.
"""

import pytest

from src.core.tenant_status import get_tenant_status, is_tenant_ad_server_configured
from tests.harness.admin_connection_readiness import AdminConnectionReadinessEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize(
    ("case", "configured", "canonical"),
    (
        ("missing connection", False, None),
        ("unknown connection", False, "unregistered"),
        ("excluded connection", False, "creative_engine"),
        ("configured Mock", True, "mock"),
        ("configured GAM alias", True, "google_ad_manager"),
        ("configured GAM service account", True, "google_ad_manager"),
        ("GAM without network", False, "google_ad_manager"),
        ("GAM without authentication", False, "google_ad_manager"),
        ("GAM OAuth fallback", True, "google_ad_manager"),
        ("configured Kevel", True, "kevel"),
        ("Kevel without credentials", False, "kevel"),
        ("Triton connector", False, "triton"),
        ("Triton alias connector", False, "triton"),
        ("configured Broadstreet", True, "broadstreet"),
        ("Broadstreet without network", False, "broadstreet"),
        ("Broadstreet without credentials", False, "broadstreet"),
    ),
)
def test_detailed_readiness_uses_the_registered_connection(integration_db, case, configured, canonical):
    with AdminConnectionReadinessEnv() as env:
        env.seed_connection(case)
        status = get_tenant_status(env.connection_tenant_id)
        assert status["exists"] is True
        assert status["is_active"] is True
        assert status["adapter_type"] == canonical
        assert status["is_configured"] is configured
        assert is_tenant_ad_server_configured(env.connection_tenant_id) is configured
        assert bool(status["missing_config"]) is not configured


def test_inactive_tenant_is_not_ready_despite_a_configured_connection(integration_db):
    with AdminConnectionReadinessEnv() as env:
        env.seed_connection("configured Mock")
        env.ensure_tenant(env.connection_tenant_id, is_active=False)
        env._commit_factory_data()
        status = get_tenant_status(env.connection_tenant_id)
        assert status["exists"] is True
        assert status["is_active"] is False
        assert status["is_configured"] is False
        assert is_tenant_ad_server_configured(env.connection_tenant_id) is False


def test_absent_tenant_remains_unconfigured(integration_db):
    with AdminConnectionReadinessEnv() as env:
        env.seed_connection("configured Mock")
        assert get_tenant_status(env.connection_tenant_id)["exists"] is True
        status = get_tenant_status("absent-operator-tenant")
        assert status["exists"] is False
        assert status["is_configured"] is False
        assert is_tenant_ad_server_configured("absent-operator-tenant") is False
