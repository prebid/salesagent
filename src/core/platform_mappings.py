"""
Resolver for a principal's adapter-specific advertiser ID.

This lives in the core layer because it is consumed by both ORM models
(``src/core/database/models.py``) and Pydantic schemas (``src/core/schemas/_base.py``).
A principal's ``platform_mappings`` is keyed by the adapter's id (``AdServerAdapter.id``).
"""

from src.core.adapter_id import GAM_ADAPTER_ID, MOCK_ADAPTER_ID, AdapterId

# Legacy field names for backwards-compatible advertiser ID lookup
_OLD_FIELD_MAP: dict[AdapterId, str] = {
    GAM_ADAPTER_ID: "gam_advertiser_id",
    MOCK_ADAPTER_ID: "mock_advertiser_id",
}


def resolve_adapter_id(platform_mappings: dict, adapter_id: AdapterId) -> str | None:
    """Resolve the adapter-specific advertiser ID from platform_mappings.

    Shared implementation for both ORM Principal.get_adapter_id()
    and Pydantic Principal.get_adapter_id().
    """
    platform_data = platform_mappings.get(adapter_id, {})
    if isinstance(platform_data, dict):
        for field in ["advertiser_id", "id", "company_id"]:
            if field in platform_data:
                return str(platform_data[field]) if platform_data[field] else None

    # Fallback to old format for backwards compatibility
    old_field = _OLD_FIELD_MAP[adapter_id]
    if old_field in platform_mappings:
        return str(platform_mappings[old_field]) if platform_mappings[old_field] else None

    return None
