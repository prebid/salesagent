"""Factory-built identities for connection construction and execution checks."""

from src.core.schemas.account import Account
from tests.factories import PrincipalFactory


def connection_identity(*, sandbox=False, vendor_mappings=True):
    identity = PrincipalFactory.make_identity(
        platform_mappings={
            "google_ad_manager": {"advertiser_id": "123"},
            "mock": {"advertiser_id": "mock-advertiser"},
            "kevel": {"advertiser_id": "kevel-advertiser"},
            "broadstreet": {"advertiser_id": "broadstreet-advertiser"},
            "triton": {"advertiser_id": "triton-advertiser"},
        }
        if vendor_mappings
        else {"mock": {"advertiser_id": "mock-advertiser"}}
    )
    return PrincipalFactory.make_account_identity(
        identity, Account(account_id="test-account", name="Test", status="active", sandbox=sandbox)
    )
