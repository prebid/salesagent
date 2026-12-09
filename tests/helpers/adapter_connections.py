"""Factory-built identities for connection construction and execution checks."""

from copy import deepcopy

from src.core.schemas.account import Account
from tests.factories import PrincipalFactory


def connection_identity(*, sandbox=False, vendor_mappings=True):
    identity = PrincipalFactory.make_identity(
        platform_mappings=connection_platform_mappings(vendor_mappings=vendor_mappings)
    )
    return PrincipalFactory.make_account_identity(
        identity, Account(account_id="test-account", name="Test", status="active", sandbox=sandbox)
    )


_CONNECTION_PLATFORM_MAPPINGS = {
    "google_ad_manager": {"advertiser_id": "123"},
    "mock": {"advertiser_id": "mock-advertiser"},
    "kevel": {"advertiser_id": "kevel-advertiser"},
    "broadstreet": {"advertiser_id": "broadstreet-advertiser"},
    "triton": {"advertiser_id": "triton-advertiser"},
}


def connection_platform_mappings(*, vendor_mappings=True):
    """Fresh factory input shared by stored and detached constructor cohorts."""
    values = _CONNECTION_PLATFORM_MAPPINGS if vendor_mappings else {"mock": _CONNECTION_PLATFORM_MAPPINGS["mock"]}
    return deepcopy(values)


REGISTERED_CONNECTION_DOCUMENTS = (
    (
        "google_ad_manager",
        {
            "network_code": "123456",
            "auth_method": "service_account",
            "encrypted_refresh_token": "stored-oauth",
            "encrypted_service_account_json": "stored-service",
            "trafficker_id": "456",
            "order_name_template": "{po_number}",
            "line_item_name_template": "{package_name}",
            "network_time_zone": "Europe/Zagreb",
            "axe_include_key": "include",
            "axe_exclude_key": "exclude",
            "axe_macro_key": "macro",
            "custom_targeting_keys": {"segment": "123"},
            "applied_team_ids": ("789",),
            "custom_targeting_value_ids": {"123": {"sports": "456"}},
        },
    ),
    ("mock", {"test_behavior": {"latency_ms": 12}, "delivery_simulation": {"enabled": True}}),
    (
        "kevel",
        {"network_id": 123, "api_key": "stored-kevel-key", "userdb_enabled": True, "frequency_capping_enabled": True},
    ),
    ("triton", {"base_url": "https://tap.example.test/v1", "auth_token": "stored-triton-key"}),
    (
        "broadstreet",
        {
            "network_id": "network-123",
            "api_key": "stored-broadstreet-token",
            "base_url": "https://broadstreet-seller.example.test/api/0",
        },
    ),
)


CONNECTION_CONSTRUCTOR_CONFIGS = (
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
    (
        "broadstreet",
        "src.adapters.broadstreet",
        "BroadstreetConnectionConfig",
        {"network_id": "network-123", "api_key": "stored-broadstreet-token"},
    ),
)
