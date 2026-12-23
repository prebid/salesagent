"""
Resolver for a principal's adapter-specific advertiser ID.

This lives in the core layer because it is consumed by both ORM models
(``src/core/database/models.py``) and Pydantic schemas (``src/core/schemas/_base.py``).
A principal's ``platform_mappings`` is keyed by the adapter's id (its module's ``ID``). The flat
``<x>_advertiser_id`` keys an older form wrote were folded under those ids by revision
3cbc20ff3d72, so nothing here knows which adapters exist.
"""


def resolve_advertiser_id(platform_mappings: dict, adapter_id: str) -> str | None:
    """The principal's advertiser on the ad server *adapter_id* names, from its platform_mappings.

    Shared implementation for both ORM Principal.advertiser_id_on()
    and Pydantic Principal.advertiser_id_on().
    """
    platform_data = platform_mappings.get(adapter_id, {})
    if isinstance(platform_data, dict):
        for field in ["advertiser_id", "id", "company_id"]:
            if field in platform_data:
                return str(platform_data[field]) if platform_data[field] else None
    return None


MOCK_ADVERTISER_PREFIX = "mock_"


def mock_platform_mapping(owner_id: str) -> dict[str, object]:
    """The mock adapter mapping for a principal."""
    return {"advertiser_id": f"{MOCK_ADVERTISER_PREFIX}{owner_id}", "enabled": True}
