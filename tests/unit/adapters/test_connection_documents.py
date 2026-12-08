"""Persisted typed documents and the exact legacy-source compatibility contract."""

import pytest
from pydantic import ValidationError

from src.adapters import get_adapter_class
from src.adapters.connection_config import decode_connection_config
from src.core.exceptions import AdCPConfigurationError

pytestmark = pytest.mark.unit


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
