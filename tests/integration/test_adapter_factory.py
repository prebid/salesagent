"""Registry construction through the tenant-scoped connection selected by the caller."""

import pytest

from src.adapters import decode_connection_config, get_adapter_class
from src.core.database.repositories.connection import ConnectionRepository
from src.core.helpers import get_adapter
from src.core.tenant_context import TenantContext
from tests.factories import AdapterConfigFactory, PrincipalFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize(
    ("adapter_key", "config"),
    [
        ("mock", {}),
        (
            "google_ad_manager",
            {
                "gam_network_code": "123456789",
                "gam_trafficker_id": "999",
                "gam_refresh_token": "fixture-oauth-token",
                "gam_network_timezone": "UTC",
                "gam_network_currency": "USD",
            },
        ),
        ("kevel", {"config_json": {"network_id": 1001, "api_key": "fixture-key"}}),
        ("triton", {"config_json": {"auth_token": "fixture-token"}}),
        ("broadstreet", {"config_json": {"network_id": "1001", "api_key": "fixture-key"}}),
    ],
)
def test_selected_connection_constructs_its_registered_adapter(bound_factory_session, adapter_key, config):
    row = AdapterConfigFactory(adapter_type=adapter_key, **config)
    identity = PrincipalFactory.make_identity(
        tenant=TenantContext.from_orm_model(row.tenant),
        platform_mappings={adapter_key: {"advertiser_id": "123"}},
    )
    connection = ConnectionRepository(bound_factory_session, row.tenant_id).get_snapshot(
        row.connection_id, decode_config=decode_connection_config
    )
    adapter = get_adapter(identity, connection)
    assert type(adapter) is get_adapter_class(adapter_key)
    assert adapter.connection_id == row.connection_id
    if adapter_key == "google_ad_manager":
        assert adapter.network_code == "123456789"
