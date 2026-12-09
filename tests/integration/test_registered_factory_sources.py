"""Internal persisted-source and constructor contracts without a buyer-wire caller.

Factories and the real decoder supply actual PostgreSQL inputs. Returned state
and corrupt ciphertext regressions do not establish counts of DB reads, decrypt
calls or external client calls. The scoped profile observes only Base RETURN,
not the earlier logger point. Buyer/admin effects belong to separate BDD work.
"""

import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import fields
from importlib import import_module

import pytest

from src.adapters import ADAPTER_REGISTRY, get_adapter_class, get_adapter_schemas
from src.adapters.base import AdServerAdapter
from src.adapters.broadstreet import BroadstreetAdapter, BroadstreetConnectionConfig
from src.adapters.connection_config import decode_connection_config
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel, KevelConnectionConfig
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.adapters.triton_digital import TritonConnectionConfig, TritonDigital
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas.account import Account
from tests.factories import AdapterConfigFactory, PrincipalFactory, TenantFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.harness._base import BareIntegrationEnv
from tests.helpers.account_seeding import seed_account_with_access
from tests.helpers.adapter_connections import (
    CONNECTION_CONSTRUCTOR_CONFIGS,
    REGISTERED_CONNECTION_DOCUMENTS,
    connection_platform_mappings,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def env(integration_db):
    with BareIntegrationEnv() as value:
        yield value


def _stored_connection(env, key, document=None, **legacy):
    tenant = TenantFactory(ad_server=key)
    AdapterConfigFactory(tenant=tenant, adapter_type=key, config_json=deepcopy(document or {}), **legacy)
    session = env.get_session()
    stored = AdapterConfigRepository(session, tenant.tenant_id).get_by_tenant()
    session.expunge(stored)
    return tenant, stored


def _stored_identity(tenant, *, sandbox=False, vendor_mappings=True, platform_mappings=None):
    desired = (
        connection_platform_mappings(vendor_mappings=vendor_mappings)
        if platform_mappings is None
        else platform_mappings
    )
    principal = PrincipalFactory(tenant=tenant, platform_mappings=deepcopy(desired))
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=principal.principal_id,
        platform_mappings=principal.platform_mappings,
    )
    account = seed_account_with_access(tenant, principal, account_id=DEFAULT_TEST_ACCOUNT_ID, sandbox=sandbox)
    return PrincipalFactory.make_account_identity(
        identity, Account.model_validate(account, from_attributes=True)
    ), desired


def _decode(stored, legacy=None):
    return decode_connection_config(stored.adapter_type, stored.config_json, legacy or {})


@contextmanager
def _base_return_observations():
    """Observe real Base RETURN scalars without replacing any owned callable."""
    previous = sys.getprofile()
    if previous is not None:
        raise RuntimeError("Base RETURN observation cannot displace an active profiler")
    code = AdServerAdapter.__init__.__code__
    observations = []

    def observe(frame, event, arg):
        if event == "return" and frame.f_code is code:
            adapter = frame.f_locals.get("self")
            value = getattr(adapter, "adapter_principal_id", "<missing>")
            binding = value if value is None or isinstance(value, str) else "<invalid>"
            observations.append((id(adapter), binding, id(getattr(adapter, "principal", None))))

    sys.setprofile(observe)
    try:
        yield observations
    finally:
        sys.setprofile(previous)


@pytest.mark.parametrize(("adapter_key", "values"), REGISTERED_CONNECTION_DOCUMENTS)
def test_registered_connection_document_roundtrips_from_persisted_row(env, adapter_key, values):
    _, stored = _stored_connection(env, adapter_key, values)
    document = deepcopy(stored.config_json)
    canonical, config = _decode(stored)
    assert canonical == adapter_key
    assert type(config) is get_adapter_class(adapter_key).connection_config_class
    assert config.model_dump(mode="json") == document
    canonical_again, restored = decode_connection_config(canonical, config.model_dump(mode="json"), {})
    assert canonical_again == canonical
    assert restored == config
    assert restored.model_dump(mode="json") == document


def test_registered_class_keys_and_aliases(env):
    assert set(ADAPTER_REGISTRY) == {
        "gam",
        "google_ad_manager",
        "mock",
        "kevel",
        "triton",
        "triton_digital",
        "broadstreet",
    }
    assert get_adapter_class("GaM") is get_adapter_class("google_ad_manager")
    assert get_adapter_class("TRITON_DIGITAL") is get_adapter_class("triton")


@pytest.mark.parametrize(("key", "module", "name", "values"), CONNECTION_CONSTRUCTOR_CONFIGS)
@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("vendor_mappings", (False, True))
def test_registered_constructor_keeps_persisted_typed_values(env, key, module, name, values, sandbox, vendor_mappings):
    tenant, stored = _stored_connection(env, key, values)
    _, config = _decode(stored)
    identity, desired = _stored_identity(tenant, sandbox=sandbox, vendor_mappings=vendor_mappings)
    assert identity.principal.platform_mappings == desired
    adapter = get_adapter_class(key).from_connection_config(config, identity=identity)
    assert type(adapter) is get_adapter_class(key)
    assert type(config) is getattr(import_module(module), name)
    assert adapter.connection_config is config
    assert adapter.tenant_id == identity.tenant_id
    assert adapter.principal is identity.principal
    for field, value in values.items():
        assert getattr(adapter.connection_config, field) == value


@pytest.mark.parametrize("key", tuple(ADAPTER_REGISTRY))
def test_sandbox_factory_selects_registered_planner_and_persisted_review_source(env, key):
    from src.adapters.sandbox import SandboxAdapter
    from src.core.helpers.adapter_helpers import get_adapter

    tenant, stored = _stored_connection(env, key, mock_manual_approval_required=True)
    identity, _ = _stored_identity(tenant, sandbox=True, vendor_mappings=False)
    adapter = get_adapter(identity)
    assert type(adapter) is SandboxAdapter
    assert type(adapter.planner) is get_adapter_class(key)
    assert adapter.planner.principal is identity.principal
    assert type(adapter.simulator) is MockAdServer
    assert adapter.simulator.manual_approval_required is True
    assert adapter.legacy_review_required_field == "mock_manual_approval_required"
    assert getattr(stored, adapter.legacy_review_required_field) is True


@pytest.mark.parametrize("vendor_mapping", [None, "production-advertiser"])
def test_public_sandbox_executes_for_the_selected_account(integration_db, vendor_mapping):
    from src.core.helpers.adapter_helpers import get_adapter
    from tests.factories.adapter import BuyToPlaceFactory
    from tests.harness.sandbox_buy import SandboxBuyEnv

    with SandboxBuyEnv() as env:
        tenant, stored = _stored_connection(env, "mock")
        mappings = {"mock": {"advertiser_id": vendor_mapping}} if vendor_mapping else {"kevel": {"advertiser_id": "42"}}
        identity, _ = _stored_identity(tenant, sandbox=True, platform_mappings=mappings)
        assert identity.principal.get_adapter_id("mock") == vendor_mapping
        buy = BuyToPlaceFactory.build(connection_id=stored.tenant_id, advertiser_id=identity.account.account_id)
        adapter = get_adapter(identity)
        placement = adapter.execute(adapter.plan(buy))
        record = env.recorded_buy(adapter.simulator, placement)
        assert placement.advertiser_id == identity.account.account_id
        assert record["buy"] == buy


@pytest.mark.parametrize("key", ("unregistered", "creative_engine"))
def test_unknown_registry_key_refuses_stored_configuration(env, key):
    _, stored = _stored_connection(env, key, _gam_refresh_token="corrupt-stored-refresh-ciphertext")
    with pytest.raises(AdCPConfigurationError):
        _decode(stored, {"gam_refresh_token": stored._gam_refresh_token})


@pytest.mark.parametrize("key", tuple(ADAPTER_REGISTRY))
def test_catalog_projection_uses_real_registered_pricing_without_mutation(env, key):
    _stored_connection(env, key)
    adapter_class = get_adapter_class(key)
    before = deepcopy(adapter_class.capabilities)
    schemas = get_adapter_schemas(key)
    assert schemas is not None
    assert schemas.capabilities is not None
    assert schemas.capabilities.supported_pricing_models == sorted(adapter_class.get_supported_pricing_models())
    for field in fields(before):
        if field.name != "supported_pricing_models":
            assert getattr(schemas.capabilities, field.name) == getattr(before, field.name)
    assert adapter_class.capabilities == before
    schemas.capabilities.supported_pricing_models.clear()
    assert adapter_class.capabilities == before
    assert get_adapter_schemas(key).capabilities.supported_pricing_models == sorted(
        adapter_class.get_supported_pricing_models()
    )


_ADAPTERS = (
    ("google_ad_manager", GoogleAdManager, GAMConnectionConfig, {"network_code": "123456"}, ("advertiser_id",)),
    ("mock", MockAdServer, MockConnectionConfig, {}, ()),
    ("kevel", Kevel, KevelConnectionConfig, {"network_id": 123}, ("advertiser_id",)),
    ("triton", TritonDigital, TritonConnectionConfig, {}, ("advertiser_id",)),
    (
        "broadstreet",
        BroadstreetAdapter,
        BroadstreetConnectionConfig,
        {"network_id": "network-123", "api_key": "stored-broadstreet-token"},
        ("advertiser_id",),
    ),
)

_CONSTRUCTIONS = [(*case, False) for case in _ADAPTERS] + [(*case, True) for case in _ADAPTERS]


@pytest.mark.parametrize(
    ("key", "adapter_class", "schema", "values", "concrete_bindings", "via_registry"), _CONSTRUCTIONS
)
@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("binding", ("omitted", None, "987654"))
def test_registered_constructor_preserves_selected_binding_and_identity(
    env, key, adapter_class, schema, values, concrete_bindings, via_registry, sandbox, binding
):
    tenant, stored = _stored_connection(env, key, values)
    _, config = _decode(stored)
    identity, desired = _stored_identity(tenant, sandbox=sandbox)
    assert identity.principal.platform_mappings == desired
    legacy_advertiser = identity.principal.get_adapter_id(key)
    assert legacy_advertiser is not None
    assert legacy_advertiser != "987654"
    expected = None if binding == "omitted" else binding
    selected = {} if binding == "omitted" else {"advertiser_id": binding}
    with _base_return_observations() as observations:
        selected_class = get_adapter_class(key) if via_registry else adapter_class
        adapter = selected_class.from_connection_config(config, identity=identity, **selected)
    assert sys.getprofile() is None
    assert type(adapter) is adapter_class
    assert type(config) is schema
    assert adapter.connection_config is config
    assert adapter.principal is identity.principal
    assert adapter.adapter_principal_id == expected
    for attribute in concrete_bindings:
        assert getattr(adapter, attribute) == expected
    assert observations == [(id(adapter), expected, id(identity.principal))]
    assert identity.principal.get_adapter_id(key) == legacy_advertiser


@pytest.mark.parametrize("key", ("unregistered", "creative_engine"))
def test_registry_refuses_unregistered_keys_before_construction(env, key):
    _, stored = _stored_connection(env, key)
    with _base_return_observations() as observations, pytest.raises(AdCPConfigurationError):
        get_adapter_class(stored.adapter_type)
    assert observations == []


@pytest.mark.parametrize(("key", "adapter_class"), (("gam", GoogleAdManager), ("triton_digital", TritonDigital)))
def test_alias_constructor_preserves_explicit_advertiser(env, key, adapter_class):
    tenant, stored = _stored_connection(env, key)
    _, config = _decode(stored)
    identity, _ = _stored_identity(tenant)
    adapter = get_adapter_class(key).from_connection_config(config, identity=identity, advertiser_id="987654")
    assert type(adapter) is adapter_class
    assert adapter.adapter_principal_id == "987654"
    assert adapter.advertiser_id == "987654"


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
def test_legacy_credential_presence_is_alias_aware_from_real_stored_bytes(
    env, adapter_key, refresh_ciphertext, service_ciphertext
):
    _, stored = _stored_connection(
        env, adapter_key, _gam_refresh_token=refresh_ciphertext, _gam_service_account_json=service_ciphertext
    )
    expected = adapter_key in ("google_ad_manager", "gam") and bool(refresh_ciphertext or service_ciphertext)
    assert AdapterConfigRepository.has_gam_credentials(stored) is expected


def test_registered_broadstreet_uses_its_persisted_document(env):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant, stored = _stored_connection(
        env, "broadstreet", {"network_id": "network-123", "api_key": "stored-broadstreet-token"}
    )
    identity, _ = _stored_identity(tenant, platform_mappings={"broadstreet": {"advertiser_id": "selected-advertiser"}})
    adapter = build_adapter(identity, stored)
    assert type(adapter) is BroadstreetAdapter
    assert adapter.connection_config.network_id == "network-123"
    assert adapter.connection_config.api_key == "stored-broadstreet-token"
    assert adapter.advertiser_id == "selected-advertiser"
    # Cache state alone is not an external-call oracle.
    assert "client" not in adapter.__dict__


@pytest.mark.parametrize("adapter_key", ("unregistered", "creative_engine"))
@pytest.mark.parametrize("sandbox", (False, True))
def test_unregistered_persisted_adapter_cannot_fall_back_to_mock(env, adapter_key, sandbox):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant, stored = _stored_connection(env, adapter_key)
    identity, _ = _stored_identity(tenant, sandbox=sandbox, vendor_mappings=False)
    with pytest.raises(AdCPConfigurationError):
        build_adapter(identity, stored)


@pytest.mark.parametrize("adapter_key", ("google_ad_manager", "gam"))
def test_gam_alias_preserves_authoritative_legacy_columns(env, adapter_key):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant, stored = _stored_connection(
        env,
        adapter_key,
        {"network_code": "654321", "encrypted_refresh_token": "document-token"},
        gam_network_code="123456",
        gam_refresh_token="legacy-refresh-token",
    )
    identity, _ = _stored_identity(tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "123"}})
    adapter = build_adapter(identity, stored)
    assert type(adapter) is GoogleAdManager
    assert adapter.network_code == "123456"
    assert adapter.client_manager.auth_manager.refresh_token == "legacy-refresh-token"


@pytest.mark.parametrize("adapter_key", ("triton", "triton_digital"))
def test_triton_alias_keeps_the_declared_connector_refusal(env, adapter_key):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant, stored = _stored_connection(env, adapter_key, triton_station_id="station-1", triton_api_key="stored-token")
    identity, _ = _stored_identity(tenant, platform_mappings={"triton": {"advertiser_id": "selected-advertiser"}})
    with pytest.raises(AdCPConfigurationError) as fault:
        build_adapter(identity, stored)
    assert fault.value.field == "live_connector"


@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("other_tenant", (False, True), ids=("missing", "foreign"))
def test_factory_requires_a_connection_owned_by_the_resolved_tenant(env, sandbox, other_tenant):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant = TenantFactory(ad_server="mock")
    identity, _ = _stored_identity(tenant, sandbox=sandbox)
    _, foreign = _stored_connection(env, "mock")
    with pytest.raises(AdCPConfigurationError):
        build_adapter(identity, foreign if other_tenant else None)


@pytest.mark.parametrize("manual_review", (False, True))
def test_live_factory_builds_typed_kevel_from_row_and_document(env, manual_review):
    from src.core.helpers.adapter_helpers import build_adapter

    tenant, row = _stored_connection(
        env,
        "kevel",
        {"network_id": 456, "frequency_capping_enabled": True},
        kevel_network_id="123",
        kevel_api_key="persisted-key",
        kevel_manual_approval_required=manual_review,
    )
    identity, _ = _stored_identity(tenant)
    adapter = build_adapter(identity, row)
    assert isinstance(adapter, Kevel)
    assert isinstance(adapter.connection_config, KevelConnectionConfig)
    assert adapter.network_id == 123
    assert adapter.frequency_capping_enabled
    assert adapter.api_key == "persisted-key"
    assert adapter.advertiser_id == identity.principal.get_adapter_id("kevel")
    assert adapter.manual_approval_required is manual_review
