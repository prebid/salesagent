"""Integration tests for GAM adapter authentication — OAuth and service account paths.

Verifies that get_adapter() correctly passes credentials from AdapterConfig (DB)
through to gam.Adapter for both authentication methods.

This is a regression harness for #1163: get_adapter() drops service_account_json,
breaking all MCP/A2A tool operations for service-account tenants.

Test approach:
- Real PostgreSQL (integration_db fixture)
- Real AdapterConfig rows with both auth methods
- Mock the googleads client (no real GAM network in CI)
- Do NOT mock the config construction path — that's what we're testing
"""

import json
import os
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete

from src.adapters import gam
from src.adapters.gam.settings import OAuth, ServiceAccount
from src.core.adapter_factory import seller_ad_server, settings_of
from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig
from src.core.database.models import Principal as ModelPrincipal
from src.core.database.models import Tenant as ModelTenant
from src.core.database.repositories.adapter_config import read_adapter_config
from src.core.resolved_identity import ResolvedIdentity
from src.core.tenant_context import TenantContext
from tests.factories.principal import PrincipalFactory
from tests.helpers.gam_credentials import service_account_json

# Test encryption key (only for tests — Fernet requires a valid key)
_TEST_ENCRYPTION_KEY = Fernet.generate_key().decode()


# Service account JSON for a key that exists only in this process. The document comes from
# tests/helpers/gam_credentials so the adapter-construction suite uses the same one: a GAM
# adapter deserializes the key when it is built (no dry-run flag exists any more), so the
# placeholder PEM that stood here was never parsed and would now fail inside google.auth.
_TEST_SA_JSON = service_account_json()


@pytest.fixture
def _encryption_key():
    """Ensure ENCRYPTION_KEY is set for AdapterConfig SA JSON encryption."""
    with patch.dict(os.environ, {"ENCRYPTION_KEY": _TEST_ENCRYPTION_KEY}):
        yield


@pytest.fixture
def oauth_tenant(integration_db, _encryption_key):
    """Create a tenant with OAuth (refresh_token) GAM auth."""
    from tests.utils.database_helpers import (
        create_principal_with_platform_mappings,
        create_tenant_with_timestamps,
    )

    tenant_id = "test_gam_auth_oauth"
    with get_db_session() as session:
        tenant = create_tenant_with_timestamps(
            tenant_id=tenant_id,
            name="OAuth GAM Tenant",
            subdomain="oauth-gam",
            is_active=True,
        )
        session.add(tenant)

        config = AdapterConfig(
            tenant_id=tenant_id,
            adapter_type="google_ad_manager",
            gam_network_code="123456789",
            gam_refresh_token="test_oauth_refresh_token",
            gam_auth_method="oauth",
            gam_trafficker_id="999",
        )
        session.add(config)

        principal = create_principal_with_platform_mappings(
            tenant_id=tenant_id,
            principal_id="oauth_principal",
            name="OAuth Principal",
            access_token="oauth_token",
            platform_mappings={"google_ad_manager": {"advertiser_id": "12345"}},
        )
        session.add(principal)
        session.commit()

        yield {
            "tenant_id": tenant_id,
            "principal_id": "oauth_principal",
            "config": config,
        }

        # Cleanup
        session.execute(delete(ModelPrincipal).where(ModelPrincipal.tenant_id == tenant_id))
        session.execute(delete(AdapterConfig).where(AdapterConfig.tenant_id == tenant_id))
        session.execute(delete(ModelTenant).where(ModelTenant.tenant_id == tenant_id))
        session.commit()


@pytest.fixture
def sa_tenant(integration_db, _encryption_key):
    """Create a tenant with service account GAM auth."""
    from tests.utils.database_helpers import (
        create_principal_with_platform_mappings,
        create_tenant_with_timestamps,
    )

    tenant_id = "test_gam_auth_sa"
    with get_db_session() as session:
        tenant = create_tenant_with_timestamps(
            tenant_id=tenant_id,
            name="SA GAM Tenant",
            subdomain="sa-gam",
            is_active=True,
        )
        session.add(tenant)

        config = AdapterConfig(
            tenant_id=tenant_id,
            adapter_type="google_ad_manager",
            gam_network_code="987654321",
            gam_refresh_token=None,  # No OAuth token — SA auth only
            gam_auth_method="service_account",
            gam_trafficker_id="888",
        )
        # Set service account JSON via property (handles encryption)
        config.gam_service_account_json = _TEST_SA_JSON
        session.add(config)

        principal = create_principal_with_platform_mappings(
            tenant_id=tenant_id,
            principal_id="sa_principal",
            name="SA Principal",
            access_token="sa_token",
            platform_mappings={"google_ad_manager": {"advertiser_id": "67890"}},
        )
        session.add(principal)
        session.commit()

        yield {
            "tenant_id": tenant_id,
            "principal_id": "sa_principal",
            "config": config,
        }

        # Cleanup
        session.execute(delete(ModelPrincipal).where(ModelPrincipal.tenant_id == tenant_id))
        session.execute(delete(AdapterConfig).where(AdapterConfig.tenant_id == tenant_id))
        session.execute(delete(ModelTenant).where(ModelTenant.tenant_id == tenant_id))
        session.commit()


def _identity_for(tenant_id: str, principal_id: str) -> ResolvedIdentity:
    """The identity ``get_adapter`` takes: the seeded tenant row, with the buyer inside.

    ``get_adapter(identity)`` reads the tenant and the principal off one object
    (commit a1b79d22d), so there is no ambient tenant to seed and no second principal
    load -- and an adapter carries no dry-run flag, because nothing could set one.
    """
    tenant = TenantContext.load(tenant_id)
    assert tenant is not None, f"the fixture must have committed tenant {tenant_id}"
    return PrincipalFactory.make_identity(principal_id=principal_id, tenant_id=tenant_id, tenant=tenant)


def _adapter_for(tenant_id: str, principal_id: str):
    """The adapter the factory builds for the tenant's one ad-server account, acting for the principal."""
    account = seller_ad_server(tenant_id)
    return account.adapter(_identity_for(tenant_id, principal_id))


@pytest.mark.integration
@pytest.mark.requires_db
class TestGamSettingsOfTheRecord:
    """GAM's settings as the factory reads them off the record: the credential each auth method stores."""

    def test_oauth_settings_hold_the_refresh_token(self, oauth_tenant, _encryption_key):
        """An OAuth tenant's settings hold its refresh token, and no service-account key."""
        settings = settings_of(gam, read_adapter_config(oauth_tenant["tenant_id"]))

        assert isinstance(settings.auth, OAuth)
        assert settings.auth.refresh_token.reveal() == "test_oauth_refresh_token"
        assert settings.network_code == "123456789"

    def test_sa_settings_hold_the_service_account_key(self, sa_tenant, _encryption_key):
        """A service-account tenant's settings hold its key, and no refresh token."""
        settings = settings_of(gam, read_adapter_config(sa_tenant["tenant_id"]))

        assert isinstance(settings.auth, ServiceAccount)
        assert json.loads(settings.auth.key_json.reveal())["type"] == "service_account"
        assert settings.network_code == "987654321"


@pytest.mark.integration
@pytest.mark.requires_db
class TestGetAdapterGAMAuth:
    """Test get_adapter() — the factory used by all MCP/A2A tool operations.

    This is where the bug lives: get_adapter() only sets refresh_token,
    so service account tenants fail with ValueError.
    """

    def test_oauth_tenant_creates_adapter_successfully(self, oauth_tenant):
        """get_adapter() with OAuth tenant must return a gam.Adapter."""
        from src.adapters import gam

        adapter = _adapter_for(oauth_tenant["tenant_id"], oauth_tenant["principal_id"])

        assert isinstance(adapter, gam.Adapter)
        assert isinstance(adapter.settings.auth, OAuth)
        assert adapter.settings.auth.refresh_token.reveal() == "test_oauth_refresh_token"

    def test_sa_tenant_creates_adapter_successfully(self, sa_tenant, _encryption_key):
        """get_adapter() with service account tenant must return a gam.Adapter.

        BUG (#1163): This currently FAILS because get_adapter() never includes
        service_account_json in the config dict. The gam.Adapter constructor
        sees refresh_token="" and service_account_json=None, so all three auth
        fields are falsy and it raises ValueError.

        After the fix, this test should pass.
        """
        from src.adapters import gam

        # This should NOT raise — but currently does (#1163)
        adapter = _adapter_for(sa_tenant["tenant_id"], sa_tenant["principal_id"])

        assert isinstance(adapter, gam.Adapter)
        assert isinstance(adapter.settings.auth, ServiceAccount)
