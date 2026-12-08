"""Shared fail probes for pure connection construction."""

import pytest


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
        "src.adapters.broadstreet.adapter.BroadstreetClient",
        "src.adapters.broadstreet.client.VendorHttpClient",
        "src.core.utils.encryption.decrypt_api_key",
        "src.core.security.outbound_http.send",
    ):
        monkeypatch.setattr(lookup, refuse)
