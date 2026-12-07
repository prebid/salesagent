"""The decoder consumes real PostgreSQL defaults without touching credentials."""

import pytest

from src.adapters import get_adapter_class
from src.adapters.connection_config import decode_connection_config
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from tests.factories import AdapterConfigFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def stored_gam_sources(factory_session):
    row = AdapterConfigFactory(
        adapter_type="google_ad_manager",
        config_json={"network_code": "document-network", "encrypted_refresh_token": "document-cipher"},
    )
    stored = AdapterConfigRepository(factory_session, row.tenant_id).get_by_tenant()
    return (
        stored.adapter_type,
        stored.config_json,
        {
            "gam_network_code": stored.gam_network_code,
            "gam_auth_method": stored.gam_auth_method,
            "gam_refresh_token": stored._gam_refresh_token,
            "gam_service_account_json": stored._gam_service_account_json,
            "gam_network_timezone": stored.gam_network_timezone,
            "custom_targeting_keys": stored.custom_targeting_keys,
        },
    )


def test_persisted_defaults_remain_authoritative_over_document_until_conversion(stored_gam_sources):
    key, document, legacy = stored_gam_sources
    assert legacy["gam_auth_method"] == "oauth"
    assert legacy["custom_targeting_keys"] == {}
    canonical, config = decode_connection_config(key, document, legacy)
    assert canonical == "google_ad_manager"
    assert config.network_code is None
    assert config.encrypted_refresh_token is None
    assert config.auth_method == "oauth"
    assert config.custom_targeting_keys == {}
    assert get_adapter_class(canonical).connection_readiness(config).missing_fields == (
        "network_code",
        "authentication",
    )
