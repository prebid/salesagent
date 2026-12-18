"""The GAM package's answers about a tenant's ad-server record (``src.adapters.gam.connection``).

Pure functions over an unsaved record: whether it carries GAM credentials, and the GAM config
built from it. Moved here with the code from ``test_adapter_config_repository.py`` (#2523).
"""

import json

import pytest
from cryptography.fernet import Fernet

from src.adapters.gam.connection import get_gam_config, has_gam_credentials
from src.core.exceptions import AdCPConfigurationError
from tests.factories import AdapterConfigFactory

_SA_JSON = json.dumps({"type": "service_account", "client_email": "test@test-project.iam.gserviceaccount.com"})


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    # The refresh token and the service-account JSON encrypt on write and decrypt on read.
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest.fixture
def oauth_record():
    return AdapterConfigFactory.build(
        tenant_id="t-oauth",
        adapter_type="google_ad_manager",
        gam_network_code="111222333",
        gam_refresh_token="test_refresh",
        gam_auth_method="oauth",
        gam_trafficker_id="100",
        gam_manual_approval_required=True,
    )


@pytest.fixture
def service_account_record():
    record = AdapterConfigFactory.build(
        tenant_id="t-sa",
        adapter_type="google_ad_manager",
        gam_network_code="444555666",
        gam_auth_method="service_account",
        gam_trafficker_id="200",
    )
    record.gam_service_account_json = _SA_JSON
    return record


@pytest.fixture
def mock_record():
    return AdapterConfigFactory.build(tenant_id="t-mock", adapter_type="mock")


def test_has_gam_credentials_oauth(oauth_record):
    assert has_gam_credentials(oauth_record) is True


def test_has_gam_credentials_service_account(service_account_record):
    assert has_gam_credentials(service_account_record) is True


def test_has_gam_credentials_false_for_mock(mock_record):
    assert has_gam_credentials(mock_record) is False


def test_get_gam_config_oauth(oauth_record):
    gam_config = get_gam_config(oauth_record)
    assert gam_config["refresh_token"] == "test_refresh"
    assert "service_account_json" not in gam_config
    assert gam_config["network_code"] == "111222333"
    assert gam_config["manual_approval_required"] is True


def test_get_gam_config_service_account(service_account_record):
    gam_config = get_gam_config(service_account_record)
    assert json.loads(gam_config["service_account_json"])["type"] == "service_account"
    assert "refresh_token" not in gam_config
    assert gam_config["network_code"] == "444555666"


def test_get_gam_config_raises_for_non_gam(mock_record):
    with pytest.raises(AdCPConfigurationError):
        get_gam_config(mock_record)
