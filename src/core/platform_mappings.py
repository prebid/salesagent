"""Advertiser ID lookup for persisted principal mappings, including historical flat IDs."""

from collections.abc import Mapping


def resolve_adapter_id(platform_mappings: Mapping[str, object], adapter_name: str) -> str | None:
    from src.adapters import principal_mapping_names

    names = principal_mapping_names(adapter_name)
    for name in names:
        mapping = platform_mappings.get(name)
        if isinstance(mapping, dict):
            for field in ("advertiser_id", "id", "company_id"):
                if field in mapping:
                    return str(mapping[field]) if mapping[field] else None
    for name in names:
        if identifier := platform_mappings.get(f"{name}_advertiser_id"):
            return str(identifier)
    return None
