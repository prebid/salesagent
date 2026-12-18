"""
Resolver for a principal's adapter-specific advertiser ID.

This lives in the core layer because it is consumed by both ORM models
(``src/core/database/models.py``) and Pydantic schemas (``src/core/schemas/_base.py``).
A principal's ``platform_mappings`` is keyed by the adapter's id (``AdServerAdapter.id``).
"""


def resolve_adapter_id(platform_mappings: dict, adapter_id: str) -> str | None:
    """Resolve the adapter-specific advertiser ID from platform_mappings.

    Shared implementation for both ORM Principal.get_adapter_id()
    and Pydantic Principal.get_adapter_id().
    """
    platform_data = platform_mappings.get(adapter_id, {})
    if isinstance(platform_data, dict):
        for field in ["advertiser_id", "id", "company_id"]:
            if field in platform_data:
                return str(platform_data[field]) if platform_data[field] else None

    # Fallback to old format for backwards compatibility: the legacy field name of each
    # adapter's advertiser id. Imported here: the adapters import this module, through
    # src.adapters.constants.
    from src.adapters.google_ad_manager import GoogleAdManager
    from src.adapters.mock_ad_server import MockAdServer

    old_field = {GoogleAdManager.id: "gam_advertiser_id", MockAdServer.id: "mock_advertiser_id"}[adapter_id]
    if old_field in platform_mappings:
        return str(platform_mappings[old_field]) if platform_mappings[old_field] else None

    return None
