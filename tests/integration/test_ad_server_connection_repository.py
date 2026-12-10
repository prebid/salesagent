"""Integration tests for ConnectionRepository.

Verifies tenant-scoped access to a tenant's ad-server connections (RFC #2529 §3) for both
OAuth and service account GAM authentication methods.
"""

import json
import os
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from src.core.database.models import AdServerConnection
from src.core.database.repositories.ad_server_connection import ConnectionRepository
from src.core.operator_errors import ConnectionNotFound
from tests.factories import TenantFactory
from tests.factories.core import tenant_connection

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

#: A connection id no tenant has.
_UNKNOWN_CONNECTION = "no_such_connection"


@pytest.fixture
def _encryption_key():
    with patch.dict(os.environ, {"ENCRYPTION_KEY": _TEST_ENCRYPTION_KEY}):
        yield


@pytest.fixture
def session(bound_factory_session, _encryption_key):
    """OAuth, service account and mock tenants, each with its one connection."""
    TenantFactory(
        tenant_id="repo_test_oauth",
        connection__adapter_type="google_ad_manager",
        connection__gam_network_code="111222333",
        connection__gam_refresh_token="test_refresh",
        connection__gam_auth_method="oauth",
        connection__gam_trafficker_id="100",
        connection__gam_manual_approval_required=True,
        connection__gam_order_name_template="Order: {buyer}",
        connection__gam_line_item_name_template="LI: {product}",
        connection__axe_include_key="hb_pb",
        connection__axe_exclude_key="hb_exclude",
        connection__custom_targeting_keys={"hb_pb": "123", "hb_source": "456"},
    )
    TenantFactory(
        tenant_id="repo_test_sa",
        connection__adapter_type="google_ad_manager",
        connection__gam_network_code="444555666",
        connection__gam_auth_method="service_account",
        connection__gam_trafficker_id="200",
        connection__gam_service_account_json=_TEST_SA_JSON,
    )
    TenantFactory(tenant_id="repo_test_mock", connection__adapter_type="mock")
    return bound_factory_session


def _connection_id(session, tenant_id: str) -> str:
    return tenant_connection(tenant_id, session).connection_id


@pytest.mark.integration
@pytest.mark.requires_db
class TestConnectionRepositoryRead:
    """Test query methods of ConnectionRepository."""

    def test_get_returns_connection(self, session):
        connection = ConnectionRepository(session, "repo_test_oauth").get(_connection_id(session, "repo_test_oauth"))
        assert connection.adapter_type == "google_ad_manager"
        assert connection.gam_network_code == "111222333"

    def test_get_raises_for_unknown_connection(self, session):
        """get refuses a connection the tenant lacks with the operator's 404."""
        repo = ConnectionRepository(session, "repo_test_oauth")
        with pytest.raises(ConnectionNotFound):
            repo.get(_UNKNOWN_CONNECTION)


@pytest.mark.integration
@pytest.mark.requires_db
class TestConnectionRepositoryLogicMethods:
    """Test pure logic methods accept a loaded connection (no DB)."""

    def _connection(self, session, tenant_id: str) -> AdServerConnection:
        return ConnectionRepository(session, tenant_id).get(_connection_id(session, tenant_id))

    def test_has_gam_credentials_oauth(self, session):
        assert ConnectionRepository.has_gam_credentials(self._connection(session, "repo_test_oauth")) is True

    def test_has_gam_credentials_service_account(self, session):
        assert ConnectionRepository.has_gam_credentials(self._connection(session, "repo_test_sa")) is True

    def test_has_gam_credentials_false_for_mock(self, session):
        assert ConnectionRepository.has_gam_credentials(self._connection(session, "repo_test_mock")) is False

    def test_get_gam_config_oauth(self, session):
        gam_config = ConnectionRepository.get_gam_config(self._connection(session, "repo_test_oauth"))
        assert gam_config["refresh_token"] == "test_refresh"
        assert "service_account_json" not in gam_config
        assert gam_config["network_code"] == "111222333"
        assert gam_config["manual_approval_required"] is True

    def test_get_gam_config_service_account(self, session):
        gam_config = ConnectionRepository.get_gam_config(self._connection(session, "repo_test_sa"))
        assert "service_account_json" in gam_config
        parsed = json.loads(gam_config["service_account_json"])
        assert parsed["type"] == "service_account"
        assert "refresh_token" not in gam_config
        assert gam_config["network_code"] == "444555666"

    def test_get_gam_config_raises_for_non_gam(self, session):
        with pytest.raises(ValueError, match="not a GAM adapter"):
            ConnectionRepository.get_gam_config(self._connection(session, "repo_test_mock"))

    def test_get_gam_targeting_config(self, session):
        targeting = ConnectionRepository.get_gam_targeting_config(self._connection(session, "repo_test_oauth"))
        assert targeting["axe_include_key"] == "hb_pb"
        assert targeting["axe_exclude_key"] == "hb_exclude"
        assert targeting["custom_targeting_keys"]["hb_pb"] == "123"

    def test_get_gam_naming_templates(self, session):
        order_tmpl, li_tmpl = ConnectionRepository.get_gam_naming_templates(
            self._connection(session, "repo_test_oauth")
        )
        assert order_tmpl == "Order: {buyer}"
        assert li_tmpl == "LI: {product}"

    def test_get_gam_naming_templates_none_when_unset(self, session):
        order_tmpl, li_tmpl = ConnectionRepository.get_gam_naming_templates(self._connection(session, "repo_test_sa"))
        assert order_tmpl is None
        assert li_tmpl is None


@pytest.mark.integration
@pytest.mark.requires_db
class TestConnectionRepositoryWrite:
    """Test write methods."""

    def test_update_custom_targeting_keys_raises_when_missing(self, session):
        """update_custom_targeting_keys refuses a connection the tenant lacks with the operator's 404."""
        repo = ConnectionRepository(session, "repo_test_mock")
        with pytest.raises(ConnectionNotFound):
            repo.update_custom_targeting_keys(_UNKNOWN_CONNECTION, {"key": "value"})
