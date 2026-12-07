"""Registered adapters build pure planning state from their declared connection values."""

from importlib import import_module
from unittest.mock import patch

import pytest

from src.adapters import ADAPTER_REGISTRY, get_adapter_class
from src.adapters.mock_ad_server import MockAdServer
from src.core.exceptions import AdCPConfigurationError
from tests.factories import AdapterConfigFactory, PrincipalFactory
from tests.helpers.adapter_connections import connection_identity

pytestmark = pytest.mark.unit


_CONFIGS = (
    (
        "google_ad_manager",
        "src.adapters.gam.connection_config",
        "GAMConnectionConfig",
        {
            "network_code": "123456",
            "encrypted_refresh_token": "stored-oauth",
            "encrypted_service_account_json": "stored-service",
        },
    ),
    ("mock", "src.adapters.mock_ad_server", "MockConnectionConfig", {}),
    ("kevel", "src.adapters.kevel", "KevelConnectionConfig", {"network_id": 123, "userdb_enabled": True}),
    ("triton", "src.adapters.triton_digital", "TritonConnectionConfig", {}),
)


def _config(module, name, values):
    return getattr(import_module(module), name)(**values)


def test_registry_has_only_ad_server_registrations_and_declared_aliases():
    assert set(ADAPTER_REGISTRY) == {"gam", "google_ad_manager", "mock", "kevel", "triton", "triton_digital"}
    assert get_adapter_class("GaM") is get_adapter_class("google_ad_manager")
    assert get_adapter_class("TRITON_DIGITAL") is get_adapter_class("triton")


def test_registry_cannot_be_mutated():
    try:
        with pytest.raises(TypeError):
            ADAPTER_REGISTRY["unexpected"] = MockAdServer
    finally:
        if "unexpected" in ADAPTER_REGISTRY:
            del ADAPTER_REGISTRY["unexpected"]


@pytest.fixture
def no_connection_io(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("connection construction performed live I/O")

    for lookup in (
        "sqlalchemy.engine.Connection._execute_context",
        "src.adapters.gam.managers.targeting.GAMTargetingManager._load_axe_keys",
        "src.adapters.gam.managers.targeting.GAMTargetingManager._load_custom_targeting_key_ids",
        "src.adapters.google_ad_manager.GAMClientManager",
        "src.adapters.kevel.VendorHttpClient",
        "src.adapters.triton_digital.VendorHttpClient",
        "src.core.utils.encryption.decrypt_api_key",
        "src.core.security.outbound_http.send",
    ):
        monkeypatch.setattr(lookup, refuse)


@pytest.mark.parametrize(("key", "module", "name", "values"), _CONFIGS)
@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("vendor_mappings", (False, True))
def test_registered_constructor_keeps_typed_values_without_live_side_effects(
    key, module, name, values, sandbox, vendor_mappings, no_connection_io
):
    config = _config(module, name, values)
    identity = connection_identity(sandbox=sandbox, vendor_mappings=vendor_mappings)
    adapter = get_adapter_class(key).from_connection_config(config, identity=identity)

    assert type(adapter) is get_adapter_class(key)
    assert adapter.connection_config is config
    assert adapter.tenant_id == identity.tenant_id
    assert adapter.principal is identity.principal
    for field, value in values.items():
        assert getattr(adapter.connection_config, field) == value


def test_gam_readiness_uses_credential_presence_without_materializing_it():
    config = _config(
        "src.adapters.gam.connection_config",
        "GAMConnectionConfig",
        {"network_code": "123456", "encrypted_refresh_token": "stored-ciphertext"},
    )
    with patch("src.core.utils.encryption.decrypt_api_key", side_effect=AssertionError("credential decryption")):
        readiness = get_adapter_class("gam").connection_readiness(config)
    assert readiness.configured is True
    assert readiness.missing_fields == ()
    assert config.model_dump(mode="json")["encrypted_refresh_token"] == "stored-ciphertext"
    assert "stored-ciphertext" not in repr(config)


def test_final_mock_document_does_not_declare_review_policy():
    config = _config("src.adapters.mock_ad_server", "MockConnectionConfig", {})
    assert "manual_approval_required" not in type(config).model_fields


@pytest.mark.parametrize(
    ("key", "field"),
    (
        ("google_ad_manager", "gam_manual_approval_required"),
        ("mock", "mock_manual_approval_required"),
        ("kevel", "kevel_manual_approval_required"),
        ("triton", None),
    ),
)
def test_registered_adapter_declares_its_legacy_review_source_outside_connection_config(key, field):
    adapter_class = get_adapter_class(key)

    assert adapter_class.__dict__["legacy_review_required_field"] == field
    assert "legacy_review_required_field" not in adapter_class.connection_config_class.model_fields
    assert "manual_approval_required" not in adapter_class.connection_config_class.model_fields


@pytest.mark.parametrize("key", tuple(ADAPTER_REGISTRY))
def test_sandbox_factory_returns_the_mock_legacy_review_source(key, no_connection_io):
    from src.core.helpers.adapter_helpers import build_adapter

    identity = connection_identity(sandbox=True, vendor_mappings=False)
    row = AdapterConfigFactory.build(
        tenant_id=identity.tenant_id,
        adapter_type=key,
        mock_manual_approval_required=True,
    )

    adapter = build_adapter(identity, row)

    assert type(adapter) is MockAdServer
    assert adapter.legacy_review_required_field == "mock_manual_approval_required"
    assert getattr(row, adapter.legacy_review_required_field) is True


@pytest.mark.parametrize("key", ("unregistered", "broadstreet", "creative_engine"))
def test_unknown_or_excluded_registration_refuses_before_credential_work(key):
    decode = import_module("src.adapters.connection_config").decode_connection_config
    with patch("src.core.utils.encryption.decrypt_api_key", side_effect=AssertionError("credential decryption")):
        with pytest.raises(AdCPConfigurationError):
            decode(key, {}, {"gam_refresh_token": "stored-ciphertext"})


def test_sandbox_decoder_normalizes_alias_and_keeps_stored_ciphertext():
    decode = import_module("src.adapters.connection_config").decode_connection_config
    with patch("src.core.utils.encryption.decrypt_api_key", side_effect=AssertionError("credential decryption")):
        key, config = decode(
            "GaM",
            {},
            {
                "gam_network_code": "123456",
                "gam_auth_method": "oauth",
                "gam_refresh_token": "stored-ciphertext",
                "gam_service_account_json": None,
            },
        )
    assert key == "google_ad_manager"
    assert config.network_code == "123456"
    assert config.encrypted_refresh_token == "stored-ciphertext"
    assert config.model_dump(mode="json")["encrypted_refresh_token"] == "stored-ciphertext"


def test_supplied_empty_gam_targeting_never_loads_legacy_database_config(no_connection_io):
    from src.adapters.gam.managers.targeting import GAMTargetingManager

    targeting = GAMTargetingManager("tenant-with-no-connection", targeting_config={})
    assert targeting.axe_include_key is None
    assert targeting.custom_targeting_key_ids == {}


def test_typed_gam_targeting_retains_preloaded_planning_values(no_connection_io):
    config = _config(
        "src.adapters.gam.connection_config",
        "GAMConnectionConfig",
        {
            "axe_include_key": "include",
            "custom_targeting_keys": {"segment": "123"},
        },
    )
    adapter = get_adapter_class("gam").from_connection_config(config, identity=connection_identity())
    assert adapter.targeting_manager.axe_include_key == "include"
    assert adapter.targeting_manager.custom_targeting_key_ids == {"segment": "123"}


def test_typed_gam_constructor_retains_root_only_legacy_advertiser_mapping(no_connection_io):
    identity = PrincipalFactory.make_identity(platform_mappings={"gam_advertiser_id": "123"})
    config = _config("src.adapters.gam.connection_config", "GAMConnectionConfig", {})
    adapter = get_adapter_class("gam").from_connection_config(config, identity=identity)
    assert adapter.advertiser_id == "123"
    assert adapter.adapter_principal_id == "123"
