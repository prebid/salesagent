"""Core's selected advertiser is the sole binding of a typed adapter instance."""

import pytest

from src.adapters import ADAPTER_REGISTRY
from src.adapters.base import AdServerAdapter
from src.adapters.broadstreet import BroadstreetAdapter, BroadstreetConnectionConfig
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel, KevelConnectionConfig
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.adapters.triton_digital import TritonConnectionConfig, TritonDigital
from src.core.exceptions import AdCPConfigurationError
from tests.helpers.adapter_connections import connection_identity

pytestmark = pytest.mark.unit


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


@pytest.fixture
def base_binding_observations(monkeypatch):
    """Observe the actual base initializer without replacing its behavior."""
    observations = []
    initialize = AdServerAdapter.__init__

    def observe(adapter, *args, **kwargs):
        initialize(adapter, *args, **kwargs)
        observations.append((adapter.adapter_principal_id, adapter.principal))

    monkeypatch.setattr(AdServerAdapter, "__init__", observe)
    return observations


_CONSTRUCTIONS = [(*case, False) for case in _ADAPTERS] + [
    (key, adapter_class, schema, values, fields, True)
    for key, adapter_class, schema, values, fields in _ADAPTERS
    if key in ADAPTER_REGISTRY
]


@pytest.mark.parametrize(
    ("key", "adapter_class", "schema", "values", "concrete_bindings", "via_registry_helper"), _CONSTRUCTIONS
)
@pytest.mark.parametrize("sandbox", (False, True))
@pytest.mark.parametrize("binding", ("omitted", None, "987654"))
def test_typed_construction_binds_only_the_selected_advertiser_from_base_initialization(
    key,
    adapter_class,
    schema,
    values,
    concrete_bindings,
    sandbox,
    binding,
    via_registry_helper,
    base_binding_observations,
    no_connection_io,
):
    identity = connection_identity(sandbox=sandbox)
    legacy_advertiser = identity.principal.get_adapter_id(key)
    assert legacy_advertiser is not None
    assert legacy_advertiser != "987654"
    expected = None if binding == "omitted" else binding
    selected = {} if binding == "omitted" else {"advertiser_id": binding}
    config = schema(**values)

    if via_registry_helper:
        # Kept inside the test: an absent private seam is a body failure, not
        # a collection error, until its reviewed implementation is delivered.
        from src.adapters import _adapter_from_connection_config

        adapter = _adapter_from_connection_config(key, config, identity=identity, **selected)
    else:
        adapter = adapter_class.from_connection_config(config, identity=identity, **selected)

    assert type(adapter) is adapter_class
    assert adapter.connection_config is config
    assert adapter.principal is identity.principal
    assert adapter.adapter_principal_id == expected
    for attribute in concrete_bindings:
        assert getattr(adapter, attribute) == expected
    assert base_binding_observations == [(expected, identity.principal)]
    assert identity.principal.get_adapter_id(key) == legacy_advertiser


@pytest.mark.parametrize("key", ("unregistered", "creative_engine", "broadstreet"))
def test_private_constructor_refuses_currently_unregistered_keys(key, no_connection_io):
    from src.adapters import _adapter_from_connection_config

    assert key not in ADAPTER_REGISTRY
    # A valid Mock config means an accidental Mock fallback would succeed,
    # rather than hide behind a wrong-config refusal.
    with pytest.raises(AdCPConfigurationError):
        _adapter_from_connection_config(
            key, MockConnectionConfig(), identity=connection_identity(), advertiser_id="987654"
        )


@pytest.mark.parametrize(
    ("key", "schema", "adapter_class"),
    (
        ("gam", GAMConnectionConfig, GoogleAdManager),
        ("triton_digital", TritonConnectionConfig, TritonDigital),
    ),
)
def test_private_constructor_preserves_registry_aliases_and_explicit_selection(
    key, schema, adapter_class, no_connection_io
):
    from src.adapters import _adapter_from_connection_config

    adapter = _adapter_from_connection_config(key, schema(), identity=connection_identity(), advertiser_id="987654")

    assert type(adapter) is adapter_class
    assert adapter.adapter_principal_id == "987654"
    assert adapter.advertiser_id == "987654"
