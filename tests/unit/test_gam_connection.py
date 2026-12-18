"""The GAM package's answers about a tenant's ad-server record (``src.adapters.gam.connection``).

Pure functions over an unsaved record: whether it carries GAM credentials. Moved here with the code from ``test_adapter_config_repository.py`` (#2523).
"""

import json

import pytest
from cryptography.fernet import Fernet

from src.adapters.gam.connection import has_gam_credentials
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
