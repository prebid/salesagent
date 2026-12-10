"""Both persisted GAM credential types reach the selected adapter (#1163)."""

import json

import pytest

from src.adapters import decode_connection_config
from src.adapters.gam import build_gam_config_from_adapter
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.database.repositories.connection import ConnectionRepository
from src.core.helpers import get_adapter
from src.core.tenant_context import TenantContext
from tests.factories import AdapterConfigFactory, PrincipalFactory
from tests.helpers.gam_credentials import service_account_json

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("auth", ["oauth", "service_account"])
def test_selected_connection_delivers_its_stored_gam_credential(bound_factory_session, auth):
    token = "test-oauth-refresh-token"
    document = service_account_json() if auth == "service_account" else None
    row = AdapterConfigFactory(
        adapter_type="google_ad_manager",
        gam_network_code="123456789",
        gam_trafficker_id="999",
        gam_network_currency="USD",
        gam_network_timezone="UTC",
        gam_auth_method=auth,
        gam_refresh_token=token if auth == "oauth" else None,
        gam_service_account_json=document,
    )
    bound_factory_session.refresh(row)
    config = build_gam_config_from_adapter(row)
    identity = PrincipalFactory.make_identity(
        tenant=TenantContext.from_orm_model(row.tenant),
        platform_mappings={"google_ad_manager": {"advertiser_id": "67890"}},
    )
    connection = ConnectionRepository(bound_factory_session, row.tenant_id).get_snapshot(
        row.connection_id, decode_config=decode_connection_config
    )
    adapter = get_adapter(identity, connection)
    assert isinstance(adapter, GoogleAdManager)
    assert adapter.network_code == config["network_code"] == "123456789"
    if auth == "oauth":
        assert adapter.refresh_token == config["refresh_token"] == token
        assert "service_account_json" not in config
    else:
        assert (
            json.loads(adapter.service_account_json)
            == json.loads(config["service_account_json"])
            == json.loads(document)
        )
        assert "refresh_token" not in config
