"""Regression test for H1: decryption failure must raise, not return None.

Three encrypted reads (gemini_api_key, GAM's service-account key, oidc_client_secret)
previously caught ValueError and returned None. Callers
interpreted None as "not configured" when it meant "configuration is broken."

GH #1078 H1.
"""

import pytest

from src.adapters import gam
from src.adapters.gam.settings import ServiceAccount
from src.core.adapter_factory import AdServerConnection
from src.core.database.models import TenantAuthConfig
from src.core.exceptions import AdCPConfigurationError
from src.core.utils.encryption import Secret
from tests.factories import AdapterConfigFactory, TenantFactory
from tests.harness._base import IntegrationEnv
from tests.helpers.gam_credentials import encrypted_with_another_key

pytestmark = [pytest.mark.requires_db, pytest.mark.integration]


class _BareEnv(IntegrationEnv):
    """Minimal integration env — just session + factory binding."""

    EXTERNAL_PATCHES = {}


class TestDecryptionFailureRaises:
    """Encrypted property getters must raise AdCPConfigurationError on failure."""

    def test_tenant_gemini_key_raises_on_corrupt_data(self, integration_db):
        """Tenant.gemini_api_key raises AdCPConfigurationError for corrupt ciphertext."""
        with _BareEnv() as env:
            tenant = TenantFactory(tenant_id="t-decrypt")

            # Write corrupt encrypted data directly
            tenant._gemini_api_key = "not-valid-fernet-token"
            env._session.commit()

            with pytest.raises(AdCPConfigurationError):
                _ = tenant.gemini_api_key

    def test_gam_service_account_key_raises_on_corrupt_data(self, integration_db):
        """GAM's stored service-account key raises AdCPConfigurationError when revealed from corrupt ciphertext."""
        with _BareEnv():
            config = AdapterConfigFactory(
                tenant=TenantFactory(tenant_id="t-decrypt2"),
                adapter_type="google_ad_manager",
                settings=gam.Settings(auth=ServiceAccount(key_json=Secret(encrypted_with_another_key("{}")))),
            )

            auth = AdServerConnection.of(config.tenant_id, config).settings_of(gam).auth
            assert isinstance(auth, ServiceAccount)
            with pytest.raises(AdCPConfigurationError):
                auth.key_json.reveal()

    def test_oidc_secret_raises_on_corrupt_data(self, integration_db):
        """TenantAuthConfig.oidc_client_secret raises on corrupt ciphertext."""
        with _BareEnv() as env:
            tenant = TenantFactory(tenant_id="t-decrypt3")
            auth_config = TenantAuthConfig(
                tenant_id=tenant.tenant_id,
                oidc_enabled=True,
                oidc_provider="google",
                oidc_client_id="test-client-id",
                oidc_client_secret_encrypted="not-valid-fernet-token",
            )
            env._session.add(auth_config)
            env._session.commit()

            with pytest.raises(AdCPConfigurationError):
                _ = auth_config.oidc_client_secret
