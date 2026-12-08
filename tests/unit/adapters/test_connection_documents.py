"""Persisted typed documents and the exact legacy-source compatibility contract."""

import pytest
from pydantic import ValidationError

from src.adapters import get_adapter_class
from src.adapters.connection_config import decode_connection_config
from src.core.exceptions import AdCPConfigurationError

pytestmark = pytest.mark.unit


_DOCUMENTS = (
    (
        "google_ad_manager",
        {
            "network_code": "123456",
            "auth_method": "service_account",
            "encrypted_refresh_token": "stored-oauth",
            "encrypted_service_account_json": "stored-service",
            "trafficker_id": "456",
            "order_name_template": "{po_number}",
            "line_item_name_template": "{package_name}",
            "network_time_zone": "Europe/Zagreb",
            "axe_include_key": "include",
            "axe_exclude_key": "exclude",
            "axe_macro_key": "macro",
            "custom_targeting_keys": {"segment": "123"},
            "applied_team_ids": ("789",),
            "custom_targeting_value_ids": {"123": {"sports": "456"}},
        },
    ),
    ("mock", {"test_behavior": {"latency_ms": 12}, "delivery_simulation": {"enabled": True}}),
    (
        "kevel",
        {"network_id": 123, "api_key": "stored-kevel-key", "userdb_enabled": True, "frequency_capping_enabled": True},
    ),
    ("triton", {"base_url": "https://tap.example.test/v1", "auth_token": "stored-triton-key"}),
    ("broadstreet", {"network_id": "network-123", "api_key": "stored-broadstreet-token"}),
)


@pytest.mark.parametrize(("adapter_key", "values"), _DOCUMENTS)
def test_registered_connection_document_roundtrips_without_legacy_values(adapter_key, values):
    schema = get_adapter_class(adapter_key).connection_config_class
    original = schema(**values)
    document = original.model_dump(mode="json")
    canonical, restored = decode_connection_config(adapter_key, document, {})
    assert canonical == adapter_key
    assert type(restored) is schema
    assert restored == original
    assert restored.model_dump(mode="json") == document


@pytest.mark.parametrize("legacy_network", (None, "legacy-network"))
def test_legacy_presence_is_authoritative_even_when_value_is_null(legacy_network):
    key, config = decode_connection_config(
        "gam",
        {
            "network_code": "document-network",
            "encrypted_refresh_token": "document-cipher",
            "network_time_zone": "America/New_York",
        },
        {
            "gam_network_code": legacy_network,
            "gam_refresh_token": None,
            "gam_network_timezone": None,
        },
    )
    assert key == "google_ad_manager"
    assert config.network_code == legacy_network
    assert config.encrypted_refresh_token is None
    assert config.network_time_zone is None


def test_gam_database_defaults_do_not_create_credentials_or_targeting():
    _, config = decode_connection_config(
        "gam",
        {},
        {
            "gam_network_code": None,
            "gam_refresh_token": None,
            "gam_service_account_json": None,
            "gam_auth_method": None,
            "gam_trafficker_id": None,
            "gam_network_timezone": None,
            "gam_order_name_template": None,
            "gam_line_item_name_template": None,
            "axe_include_key": None,
            "axe_exclude_key": None,
            "axe_macro_key": None,
            "custom_targeting_keys": None,
        },
    )
    assert config.auth_method == "oauth"
    assert config.custom_targeting_keys == {}
    assert get_adapter_class("gam").connection_readiness(config).missing_fields == ("network_code", "authentication")


def test_invalid_timezone_is_refused_when_the_schema_accepts_direct_values():
    with pytest.raises(ValidationError):
        get_adapter_class("gam").connection_config_class(network_time_zone="invalid/zone")
    with pytest.raises(AdCPConfigurationError):
        decode_connection_config("gam", {"network_time_zone": "invalid/zone"}, {})


def test_canonical_targeting_document_stays_strict_about_null_and_wrong_types():
    schema = get_adapter_class("gam").connection_config_class
    for value in (None, ["segment"]):
        with pytest.raises(ValidationError):
            schema(custom_targeting_keys=value)
