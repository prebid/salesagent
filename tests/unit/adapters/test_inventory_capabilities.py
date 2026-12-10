"""Inventory feature discovery needs class metadata, not a live connection."""

import pytest

from src.adapters import get_adapter_schemas

pytestmark = pytest.mark.unit


def test_gam_declares_inventory_operations_without_live_initialization(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("inventory feature discovery performed live initialization")

    for target in (
        "src.adapters.google_ad_manager.GAMClientManager",
        "src.core.database.database_session.get_db_session",
        "src.core.utils.encryption.decrypt_api_key",
    ):
        monkeypatch.setattr(target, refuse)

    schemas = get_adapter_schemas("gam")

    assert schemas.capabilities.supports_inventory_sync is True
    assert schemas.capabilities.supports_inventory_profiles is True
