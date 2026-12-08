"""The compatibility factory honors persisted source columns and real registrations.

This internal constructor/source contract has no standalone wire operation. The
existing UC006 BDD scenarios separately grade catalogue and no-upload behavior.
"""

from unittest.mock import patch, sentinel

import pytest
from cryptography.fernet import Fernet

from src.adapters.broadstreet import BroadstreetAdapter
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.config import load_settings
from src.core.database.models import AdapterConfig as ModelAdapterConfig
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.exceptions import AdCPConfigurationError
from src.core.helpers.adapter_helpers import build_adapter
from src.core.schemas.account import Account
from tests.factories import AdapterConfigFactory, PrincipalFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("adapter_key", ("google_ad_manager", "gam", "mock", "unregistered", "creative_engine"))
@pytest.mark.parametrize(
    ("refresh_ciphertext", "service_ciphertext"),
    (
        ("corrupt-stored-refresh-ciphertext", None),
        (None, "corrupt-stored-service-ciphertext"),
        ("corrupt-stored-refresh-ciphertext", "corrupt-stored-service-ciphertext"),
        (None, None),
    ),
)
def test_legacy_credential_presence_is_alias_aware_and_never_opens_credentials(
    factory_session, monkeypatch, adapter_key, refresh_ciphertext, service_ciphertext
):
    row = AdapterConfigFactory(
        adapter_type=adapter_key,
        _gam_refresh_token=refresh_ciphertext,
        _gam_service_account_json=service_ciphertext,
    )
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    expected = adapter_key in ("google_ad_manager", "gam") and bool(refresh_ciphertext or service_ciphertext)

    def refuse(*args, **kwargs):
        raise AssertionError("credential presence performed credential or database I/O")

    # Probe the actual property lookup sites, after the real persisted row was
    # loaded. Invalid stored ciphertext is still presence; execution validates it.
    with monkeypatch.context() as probes:
        probes.setattr(ModelAdapterConfig, "gam_refresh_token", property(refuse))
        probes.setattr(ModelAdapterConfig, "gam_service_account_json", property(refuse))
        probes.setattr("sqlalchemy.engine.Connection._execute_context", refuse)
        assert AdapterConfigRepository.has_gam_credentials(stored) is expected


def test_registered_broadstreet_uses_its_persisted_document(factory_session, monkeypatch):
    row = AdapterConfigFactory(
        adapter_type="broadstreet",
        config_json={"network_id": "network-123", "api_key": "stored-broadstreet-token"},
    )
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    identity = PrincipalFactory.make_identity(
        tenant_id=row.tenant_id,
        platform_mappings={"broadstreet": {"advertiser_id": "selected-advertiser"}},
    )

    def refuse(*args, **kwargs):
        raise AssertionError("catalog construction performed live I/O")

    with monkeypatch.context() as probes:
        for lookup in (
            "sqlalchemy.engine.Connection._execute_context",
            "src.adapters.broadstreet.adapter.BroadstreetClient",
            "src.adapters.broadstreet.client.VendorHttpClient",
        ):
            probes.setattr(lookup, refuse)
        adapter = build_adapter(identity, stored)

    assert type(adapter) is BroadstreetAdapter
    assert adapter.connection_config.network_id == "network-123"
    assert adapter.connection_config.api_key == "stored-broadstreet-token"
    assert adapter.advertiser_id == "selected-advertiser"
    assert "client" not in adapter.__dict__


@pytest.mark.parametrize("adapter_key", ("unregistered", "creative_engine"))
@pytest.mark.parametrize("sandbox", (False, True))
def test_unregistered_persisted_adapter_cannot_fall_back_to_mock(factory_session, adapter_key, sandbox):
    row = AdapterConfigFactory(adapter_type=adapter_key)
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    identity = PrincipalFactory.make_identity(tenant_id=row.tenant_id)
    identity = PrincipalFactory.make_account_identity(
        identity, Account(account_id="selected-account", name="Selected", status="active", sandbox=sandbox)
    )

    with pytest.raises(AdCPConfigurationError):
        build_adapter(identity, stored)


@pytest.mark.parametrize("adapter_key", ("google_ad_manager", "gam"))
def test_gam_alias_preserves_authoritative_legacy_columns(factory_session, monkeypatch, adapter_key):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    load_settings()
    row = AdapterConfigFactory(
        adapter_type=adapter_key,
        gam_network_code="123456",
        gam_refresh_token="legacy-refresh-token",
        config_json={"network_code": "654321", "encrypted_refresh_token": "document-token"},
    )
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    identity = PrincipalFactory.make_identity(
        tenant_id=row.tenant_id,
        platform_mappings={"google_ad_manager": {"advertiser_id": "123"}},
    )

    with (
        patch("src.adapters.gam.auth.oauth2.GoogleRefreshTokenClient", return_value=sentinel.oauth) as oauth,
        patch("src.adapters.gam.client.ad_manager.AdManagerClient", return_value=sentinel.client) as client,
    ):
        adapter = build_adapter(identity, stored)
        assert adapter.client is sentinel.client

    assert type(adapter) is GoogleAdManager
    assert adapter.network_code == "123456"
    assert oauth.call_args.kwargs["refresh_token"] == "legacy-refresh-token"
    client.assert_called_once_with(sentinel.oauth, "Prebid Sales Agent", network_code="123456")


@pytest.mark.parametrize("adapter_key", ("triton", "triton_digital"))
def test_triton_alias_keeps_the_existing_live_connector_refusal(factory_session, adapter_key):
    row = AdapterConfigFactory(adapter_type=adapter_key, triton_station_id="station-1", triton_api_key="stored-token")
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    identity = PrincipalFactory.make_identity(
        tenant_id=row.tenant_id,
        platform_mappings={"triton": {"advertiser_id": "selected-advertiser"}},
    )

    with pytest.raises(AdCPConfigurationError) as fault:
        build_adapter(identity, stored)
    assert fault.value.field == "auth_token"
