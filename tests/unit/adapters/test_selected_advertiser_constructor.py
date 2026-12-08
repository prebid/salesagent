"""Core's selected advertiser is the sole binding of a typed adapter instance."""

import pytest

from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.triton_digital import TritonConnectionConfig, TritonDigital
from tests.helpers.adapter_connections import connection_identity

pytestmark = pytest.mark.unit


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
