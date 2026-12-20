"""Integration tests for AdapterConfigRepository.

Verifies tenant-scoped access to adapter configuration for both OAuth
and service account GAM authentication methods.

Part of the AdapterConfigRepository introduction ( epic).
Redesigned in : fail-loud get_by_tenant, pure logic methods.
"""

import json
import os
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete

from src.adapters import gam, mock
from src.adapters.gam.settings import OAuth, ServiceAccount
from src.core.adapter_factory import settings_of, store_settings
from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig
from src.core.database.models import Tenant as ModelTenant
from src.core.database.repositories.adapter_config import (
    AdapterConfigRepository,
    TenantNotConfiguredError,
    read_adapter_config,
)
from src.core.exceptions import AdCPInternalError

# Test encryption key
_TEST_ENCRYPTION_KEY = Fernet.generate_key().decode()

_TEST_SA_JSON = json.dumps(
    {
        "type": "service_account",
        "project_id": "test-project",
        "private_key_id": "key123",
        "private_key": "-----BEGIN PRIVATE KEY-----\nMIIEvgIBADANBg==\n-----END PRIVATE KEY-----\n",
        "client_email": "test@test-project.iam.gserviceaccount.com",
        "client_id": "123456789",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
)


@pytest.fixture
def _encryption_key():
    with patch.dict(os.environ, {"ENCRYPTION_KEY": _TEST_ENCRYPTION_KEY}):
        yield


@pytest.fixture
def _tenants(integration_db, _encryption_key):
    """Create OAuth, SA, and unconfigured tenants with AdapterConfig rows."""
    from tests.utils.database_helpers import create_tenant_with_timestamps

    with get_db_session() as session:
        # OAuth tenant
        session.add(
            create_tenant_with_timestamps(
                tenant_id="repo_test_oauth",
                name="OAuth",
                subdomain="oauth",
                is_active=True,
            )
        )
        session.add(
            AdapterConfig(
                tenant_id="repo_test_oauth",
                adapter_type="google_ad_manager",
                config_json=gam.Settings(
                    network_code="111222333",
                    auth=OAuth.for_token("test_refresh"),
                    trafficker_id="100",
                    manual_approval_required=True,
                    order_name_template="Order: {buyer}",
                    line_item_name_template="LI: {product}",
                    axe_include_key="hb_pb",
                    axe_exclude_key="hb_exclude",
                    custom_targeting_key_ids={"hb_pb": "123", "hb_source": "456"},
                ),
            )
        )

        # Service account tenant
        session.add(create_tenant_with_timestamps(tenant_id="repo_test_sa", name="SA", subdomain="sa", is_active=True))
        session.add(
            AdapterConfig(
                tenant_id="repo_test_sa",
                adapter_type="google_ad_manager",
                config_json=gam.Settings(
                    network_code="444555666", trafficker_id="200", auth=ServiceAccount.for_key(_TEST_SA_JSON)
                ),
            )
        )

        # Mock adapter tenant (not GAM)
        session.add(
            create_tenant_with_timestamps(tenant_id="repo_test_mock", name="Mock", subdomain="mock", is_active=True)
        )
        session.add(
            AdapterConfig(
                tenant_id="repo_test_mock",
                adapter_type="mock",
            )
        )

        # Unconfigured tenant (no AdapterConfig row)
        session.add(
            create_tenant_with_timestamps(tenant_id="repo_test_none", name="None", subdomain="none", is_active=True)
        )

        session.commit()
        yield

        # Cleanup
        for tid in ["repo_test_oauth", "repo_test_sa", "repo_test_mock", "repo_test_none"]:
            session.execute(delete(AdapterConfig).where(AdapterConfig.tenant_id == tid))
            session.execute(delete(ModelTenant).where(ModelTenant.tenant_id == tid))
        session.commit()


@pytest.mark.integration
@pytest.mark.requires_db
class TestAdapterConfigRepositoryRead:
    """Test query methods of AdapterConfigRepository."""

    def test_get_by_tenant_returns_config(self, _tenants, _encryption_key):
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_oauth")
            config = repo.get_by_tenant()
        assert config is not None
        assert config.adapter_type == "google_ad_manager"
        assert settings_of(gam, config).network_code == "111222333"

    def test_get_by_tenant_raises_for_unconfigured(self, _tenants):
        """get_by_tenant raises TenantNotConfiguredError when row missing."""
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_none")
            # The tenant id moved OUT of the message and INTO details.tenant_id
        # (salesagent-rys3u.5): AdCPSalesAgentError has no message parameter, so the sentence
        # comes from CODE_TABLE and the identifier is machine-readable instead of
        # findable only by regex over prose.
        with pytest.raises(TenantNotConfiguredError) as exc_info:
            repo.get_by_tenant()

    def test_find_by_tenant_returns_config(self, _tenants, _encryption_key):
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_oauth")
            config = repo.find_by_tenant()
        assert config is not None
        assert config.adapter_type == "google_ad_manager"

    def test_find_by_tenant_returns_none_for_unconfigured(self, _tenants):
        """find_by_tenant returns None when row missing (normal-absence case)."""
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_none")
            config = repo.find_by_tenant()
        assert config is None

    def test_require_adapter_type_reads_the_record(self, _tenants):
        from tests.harness._base import IntegrationEnv

        with IntegrationEnv() as env:
            assert AdapterConfigRepository(env.get_session(), "repo_test_oauth").require_adapter_type() == (
                "google_ad_manager"
            )

    def test_require_adapter_type_refuses_a_tenant_without_a_record(self, _tenants):
        from src.core.operator_errors import NoAdapterConfigured
        from tests.harness._base import IntegrationEnv

        with IntegrationEnv() as env, pytest.raises(NoAdapterConfigured):
            AdapterConfigRepository(env.get_session(), "repo_test_none").require_adapter_type()


@pytest.mark.integration
@pytest.mark.requires_db
class TestAdapterConfigRepositoryWrite:
    """Test the write methods."""

    def test_store_settings_writes_the_document_settings_of_reads_back(self, _tenants, _encryption_key):
        """The factory stores a settings model as the record's document, and reads it back."""
        from tests.harness._base import IntegrationEnv

        with IntegrationEnv() as env:
            repo = AdapterConfigRepository(env.get_session(), "repo_test_mock")
            store_settings(repo.get_by_tenant(), mock.Settings(manual_approval_required=True, currencies=["EUR"]))
            env.get_session().commit()
        stored = settings_of(mock, read_adapter_config("repo_test_mock"))
        assert stored.manual_approval_required is True
        assert stored.supported_currencies() == frozenset({"EUR"})

    def test_store_settings_refuses_another_adapters_settings(self, _tenants, _encryption_key):
        """A record holds the settings of the adapter it names: GAM's settings on the mock's record are refused."""
        from src.adapters import gam
        from tests.harness._base import IntegrationEnv

        with IntegrationEnv() as env:
            record = AdapterConfigRepository(env.get_session(), "repo_test_mock").get_by_tenant()
            with pytest.raises(AdCPInternalError):
                store_settings(record, gam.Settings(network_code="123"))

    def test_choosing_another_adapter_starts_its_settings_afresh(self, _tenants, _encryption_key):
        """A record switched to another adapter holds that adapter's defaults, not the old document."""
        from tests.harness._base import IntegrationEnv

        with IntegrationEnv() as env:
            AdapterConfigRepository(env.get_session(), "repo_test_oauth").choose_adapter("mock")
            env.get_session().commit()
        assert settings_of(mock, read_adapter_config("repo_test_oauth")) == mock.Settings()
