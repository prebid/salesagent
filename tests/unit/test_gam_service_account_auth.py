"""Unit tests for GAM service account authentication."""

import json
from unittest.mock import Mock, patch

import pytest
from cryptography.fernet import Fernet

from src.adapters.gam.auth import GAMAuthManager
from src.adapters.gam.settings import OAuth, ServiceAccount
from src.core.exceptions import AdCPConfigurationError
from src.core.utils.encryption import Secret


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    # The credential is a Secret: encrypted when built, decrypted when the client signs in.
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())


def _service_account(key_json: str) -> ServiceAccount:
    return ServiceAccount(key_json=Secret.encrypt(key_json))


def test_gam_auth_manager_accepts_service_account_json():
    """Test that GAMAuthManager accepts service account JSON."""
    service_account_json = json.dumps(
        {
            "type": "service_account",
            "project_id": "test-project",
            "private_key_id": "key123",
            "private_key": "-----BEGIN PRIVATE KEY-----\ntest\n-----END PRIVATE KEY-----\n",
            "client_email": "test@test-project.iam.gserviceaccount.com",
            "client_id": "123456789",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )

    auth_manager = GAMAuthManager(_service_account(service_account_json))

    assert auth_manager.get_auth_method() == "service_account"


def test_gam_auth_manager_accepts_oauth():
    """Test that GAMAuthManager accepts OAuth refresh token."""
    auth_manager = GAMAuthManager(OAuth(refresh_token=Secret.encrypt("test_refresh_token")))

    assert auth_manager.get_auth_method() == "oauth"


def test_gam_auth_manager_requires_auth_method():
    """Test that GAMAuthManager requires a credential."""
    with pytest.raises(AdCPConfigurationError):
        GAMAuthManager(None)


def test_service_account_json_invalid_format():
    """Test that invalid JSON is rejected."""
    auth_manager = GAMAuthManager(_service_account("not valid json"))

    with pytest.raises(AdCPConfigurationError):
        auth_manager.get_credentials()


@patch("src.adapters.gam.auth.google.oauth2.service_account.Credentials.from_service_account_info")
def test_service_account_credentials_creation(mock_from_info):
    """Test that service account credentials are created and wrapped correctly."""
    from googleads.oauth2 import GoogleCredentialsClient

    service_account_json = json.dumps(
        {
            "type": "service_account",
            "project_id": "test-project",
            "private_key_id": "key123",
            "private_key": "-----BEGIN PRIVATE KEY-----\ntest\n-----END PRIVATE KEY-----\n",
            "client_email": "test@test-project.iam.gserviceaccount.com",
        }
    )

    mock_credentials = Mock()
    mock_from_info.return_value = mock_credentials

    auth_manager = GAMAuthManager(_service_account(service_account_json))
    oauth2_client = auth_manager.get_credentials()

    # Verify it returns a GoogleCredentialsClient wrapper
    assert isinstance(oauth2_client, GoogleCredentialsClient)
    mock_from_info.assert_called_once()
    call_args = mock_from_info.call_args
    assert call_args[1]["scopes"] == ["https://www.googleapis.com/auth/dfp"]


@patch("src.adapters.gam.auth.google.oauth2.service_account.Credentials.from_service_account_info")
def test_service_account_returns_compatible_oauth2_client(mock_from_info):
    """Test that service account returns an OAuth2 client compatible with AdManagerClient."""
    from googleads.oauth2 import GoogleOAuth2Client

    service_account_json = json.dumps(
        {
            "type": "service_account",
            "project_id": "test-project",
            "private_key_id": "key123",
            "private_key": "-----BEGIN PRIVATE KEY-----\ntest\n-----END PRIVATE KEY-----\n",
            "client_email": "test@test-project.iam.gserviceaccount.com",
        }
    )

    mock_credentials = Mock()
    mock_from_info.return_value = mock_credentials

    auth_manager = GAMAuthManager(_service_account(service_account_json))
    oauth2_client = auth_manager.get_credentials()

    # Verify it's a subclass of GoogleOAuth2Client (required by AdManagerClient)
    assert isinstance(oauth2_client, GoogleOAuth2Client)
