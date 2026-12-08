"""Broadstreet connection values support pure planning and deferred live access."""

import pytest
from pydantic import ValidationError

from src.adapters.broadstreet import BroadstreetAdapter, BroadstreetClient, BroadstreetConnectionConfig
from src.core.exceptions import AdCPConfigurationError
from tests.helpers.adapter_connections import connection_identity

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("vendor_mappings", (False, True))
def test_typed_construction_is_pure_even_with_a_stored_token(sandbox, vendor_mappings, no_connection_io):
    config = BroadstreetConnectionConfig(network_id="network-123", api_key="stored-broadstreet-token")
    identity = connection_identity(sandbox=sandbox, vendor_mappings=vendor_mappings)

    adapter = BroadstreetAdapter.from_connection_config(config, identity=identity)

    assert adapter.connection_config is config
    assert adapter.principal is identity.principal
    assert adapter.tenant_id == identity.tenant_id
    assert adapter.advertiser_id is None
    assert adapter.adapter_principal_id is None


@pytest.mark.parametrize(
    ("values", "missing"),
    (({}, ("network_id", "api_key")), ({"network_id": "network-123"}, ("api_key",))),
)
def test_readiness_reports_missing_live_connection_inputs_without_io(values, missing, no_connection_io):
    config = BroadstreetConnectionConfig(**values)

    readiness = BroadstreetAdapter.connection_readiness(config)

    assert readiness.configured is False
    assert readiness.missing_fields == missing


def test_stored_secret_survives_json_but_is_not_in_representations():
    config = BroadstreetConnectionConfig(network_id="network-123", api_key="stored-broadstreet-token")

    assert config.model_dump(mode="json")["api_key"] == "stored-broadstreet-token"
    assert "stored-broadstreet-token" not in repr(config)


def test_final_config_has_no_alternate_advertiser_binding():
    assert "default_advertiser_id" not in BroadstreetConnectionConfig.model_fields
    with pytest.raises(ValidationError):
        BroadstreetConnectionConfig(
            network_id="network-123", api_key="stored-broadstreet-token", default_advertiser_id="unselected-advertiser"
        )


def test_stored_default_advertiser_requires_explicit_conversion_instead_of_silent_loss():
    with pytest.raises(ValidationError):
        BroadstreetConnectionConfig.model_validate(
            {
                "network_id": "network-123",
                "api_key": "stored-broadstreet-token",
                "default_advertiser_id": "legacy-advertiser",
            },
            extra="ignore",
        )


def test_live_client_access_materializes_the_exact_stored_token_and_network():
    config = BroadstreetConnectionConfig(network_id="network-123", api_key="stored-broadstreet-token")
    adapter = BroadstreetAdapter.from_connection_config(
        config, identity=connection_identity(), advertiser_id="selected-advertiser"
    )

    client = adapter.client

    assert isinstance(client, BroadstreetClient)
    assert adapter.client is client
    assert client.network_id == "network-123"
    assert client.access_token == "stored-broadstreet-token"
    assert client._vendor.params["access_token"] == "stored-broadstreet-token"
    manager = adapter.campaign_manager
    assert adapter.campaign_manager is manager
    assert manager.client is client
    assert manager.advertiser_id == "selected-advertiser"
    assert adapter.principal.get_adapter_id("broadstreet") == "broadstreet-advertiser"


@pytest.mark.parametrize("live_access", ("client", "campaign_manager"))
def test_missing_live_advertiser_is_refused_before_client_or_manager_io(live_access, no_connection_io):
    config = BroadstreetConnectionConfig(network_id="network-123", api_key="stored-broadstreet-token")
    adapter = BroadstreetAdapter.from_connection_config(config, identity=connection_identity())

    with pytest.raises(AdCPConfigurationError) as fault:
        _ = getattr(adapter, live_access)
    assert fault.value.field == "advertiser_id"


def test_direct_connection_schema_roundtrips_its_declared_persisted_document():
    original = BroadstreetConnectionConfig(network_id="network-123", api_key="stored-broadstreet-token")
    document = original.model_dump(mode="json")

    restored = BroadstreetConnectionConfig.model_validate({"config_document": document}, extra="ignore")

    assert restored == original
    assert restored.model_dump(mode="json") == document
