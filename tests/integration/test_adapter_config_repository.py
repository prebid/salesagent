"""Integration tests for AdapterConfigRepository.

Verifies tenant-scoped access to adapter configuration for both OAuth
and service account GAM authentication methods.

Part of the AdapterConfigRepository introduction ( epic).
"""

import json
import os
import threading
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete

from src.adapters import gam, mock
from src.adapters.gam.settings import OAuth, ServiceAccount
from src.core.adapter_factory import AdServerConnection, edited_settings, settings_for_edit, store_settings
from src.core.database.database_session import get_db_session, get_separate_session
from src.core.database.models import AdapterConfig
from src.core.database.models import Tenant as ModelTenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository, read_adapter_config
from tests.harness._base import IntegrationEnv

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

    def test_find_by_tenant_returns_config(self, _tenants, _encryption_key):
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_oauth")
            config = repo.find_by_tenant()
        assert config is not None
        assert config.adapter_type == "google_ad_manager"
        assert AdServerConnection.of(config.tenant_id, config).settings_of(gam).network_code == "111222333"

    def test_find_by_tenant_returns_none_for_unconfigured(self, _tenants):
        """find_by_tenant returns None when row missing (normal-absence case)."""
        with get_db_session() as session:
            repo = AdapterConfigRepository(session, "repo_test_none")
            config = repo.find_by_tenant()
        assert config is None


@pytest.mark.integration
@pytest.mark.requires_db
class TestSettingsStore:
    """The adapter factory's store: the one write of a tenant's settings, and the read for a change."""

    def test_the_stored_settings_name_their_adapter_and_read_back(self, _tenants, _encryption_key):
        """The record's id is derived from the settings, for a new record and for one that named another adapter."""
        stored = mock.Settings(manual_approval_required=True, currencies=["EUR"])
        for tenant_id in ("repo_test_none", "repo_test_oauth"):
            with IntegrationEnv() as env:
                store_settings(AdapterConfigRepository(env.get_session(), tenant_id), stored)
                env.get_session().commit()
            assert AdServerConnection.of(tenant_id, read_adapter_config(tenant_id)).settings_of(mock) == stored

    def test_choosing_another_adapter_starts_from_its_defaults(self, _tenants, _encryption_key):
        with IntegrationEnv() as env:
            session = env.get_session()
            assert (
                settings_for_edit(AdapterConfigRepository(session, "repo_test_oauth"), chosen=mock.ID)
                == mock.Settings()
            )
            kept = settings_for_edit(AdapterConfigRepository(session, "repo_test_oauth"), chosen=gam.ID)
            assert kept == settings_for_edit(AdapterConfigRepository(session, "repo_test_oauth"), gam)
            assert settings_for_edit(AdapterConfigRepository(session, "repo_test_none"), gam) == gam.Settings()

    def test_a_change_waits_for_the_one_in_progress_and_keeps_it(self, _tenants, _encryption_key):
        """Two operators change different settings of one tenant at once: both changes are stored.

        The second edit starts while the first holds the record, on a connection of its own. It
        has read the record already, as a page that loads the tenant first does, so a store that
        edited that copy, or one that did not wait, would write the first change away.
        """
        waiting = threading.Event()
        failures: list[BaseException] = []

        def _second_edit() -> None:
            try:
                with get_separate_session() as session:
                    # Held, so the session keeps this copy for the edit to find.
                    read_before = AdapterConfigRepository(session, "repo_test_oauth").find_by_tenant()
                    assert read_before is not None
                    waiting.set()
                    with edited_settings(AdapterConfigRepository(session, "repo_test_oauth"), gam) as settings:
                        settings.trafficker_id = "999"
                    session.commit()
            except BaseException as e:
                failures.append(e)
                waiting.set()

        with get_separate_session() as session:
            with edited_settings(AdapterConfigRepository(session, "repo_test_oauth"), gam) as settings:
                second = threading.Thread(target=_second_edit)
                second.start()
                assert waiting.wait(timeout=10)
                second.join(timeout=1)
                assert second.is_alive(), "the second edit did not wait for the first"
                settings.network_code = "888"
            session.commit()
        second.join(timeout=10)

        assert not failures, failures
        stored = AdServerConnection.of("repo_test_oauth", read_adapter_config("repo_test_oauth")).settings_of(gam)
        assert (stored.network_code, stored.trafficker_id) == ("888", "999")
