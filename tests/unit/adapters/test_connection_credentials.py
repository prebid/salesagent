"""The typed constructor defers live authentication without losing the live path."""

import json
from unittest.mock import patch, sentinel

import pytest
from cryptography.fernet import Fernet

from src.adapters import get_adapter_class
from src.adapters.connection_config import decode_connection_config
from src.core.config import load_settings
from src.core.exceptions import AdCPConfigurationError
from src.core.utils.encryption import encrypt_api_key
from tests.helpers.adapter_connections import connection_identity

pytestmark = pytest.mark.unit


@pytest.fixture
def encrypted_credentials(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GAM_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GAM_OAUTH_CLIENT_SECRET", "GOCSPX-test-secret")
    load_settings()
    return {
        "gam_refresh_token": encrypt_api_key("test-refresh-token"),
        "gam_service_account_json": encrypt_api_key(json.dumps({"client_email": "test@example.org"})),
        "gam_network_code": "123456",
    }


@pytest.mark.parametrize(
    ("method", "service_account", "expected_auth"),
    (("oauth", True, "oauth"), ("service_account", True, "service_account"), ("service_account", False, "oauth")),
)
def test_typed_live_access_decrypts_selected_credential_and_initializes_client(
    encrypted_credentials, method, service_account, expected_auth
):
    legacy = {**encrypted_credentials, "gam_auth_method": method}
    if not service_account:
        legacy["gam_service_account_json"] = None
    identity = connection_identity()
    key, config = decode_connection_config("gam", {}, legacy)
    adapter = get_adapter_class(key).from_connection_config(config, identity=identity)
    assert adapter.connection_config is config
    assert adapter.connection_readiness(config).configured

    with (
        patch("src.adapters.gam.auth.oauth2.GoogleRefreshTokenClient", return_value=sentinel.oauth) as oauth,
        patch(
            "src.adapters.gam.auth.google.oauth2.service_account.Credentials.from_service_account_info",
            return_value=sentinel.service_account,
        ) as service,
        patch("src.adapters.gam.auth.oauth2.GoogleCredentialsClient", return_value=sentinel.wrapped_service) as wrap,
        patch("src.adapters.gam.client.ad_manager.AdManagerClient", return_value=sentinel.client) as client,
    ):
        assert adapter.client is sentinel.client
        assert adapter.client is sentinel.client
        if expected_auth == "oauth":
            oauth.assert_called_once_with(
                client_id="test-client.apps.googleusercontent.com",
                client_secret="GOCSPX-test-secret",
                refresh_token="test-refresh-token",
            )
            service.assert_not_called()
            wrap.assert_not_called()
            credentials = sentinel.oauth
        else:
            service.assert_called_once_with(
                {"client_email": "test@example.org"}, scopes=["https://www.googleapis.com/auth/dfp"]
            )
            wrap.assert_called_once_with(sentinel.service_account)
            oauth.assert_not_called()
            credentials = sentinel.wrapped_service
        client.assert_called_once_with(credentials, "Prebid Sales Agent", network_code="123456")
    assert adapter.client_manager.config.value is config


def test_invalid_selected_service_account_refuses_without_oauth_fallback(encrypted_credentials):
    identity = connection_identity()
    legacy = {
        **encrypted_credentials,
        "gam_auth_method": "service_account",
        "gam_service_account_json": "invalid-ciphertext",
    }
    key, config = decode_connection_config("gam", {}, legacy)
    adapter = get_adapter_class(key).from_connection_config(config, identity=identity)
    with patch("src.adapters.gam.auth.oauth2.GoogleRefreshTokenClient") as oauth:
        with pytest.raises(AdCPConfigurationError) as fault:
            _ = adapter.client
        assert fault.value.field == "authentication"
        oauth.assert_not_called()
