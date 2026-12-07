"""Helper modules for Prebid Sales Agent.

This package contains modular helper functions extracted from main.py for better maintainability:
- adapter_helpers: Adapter instance creation and configuration
- creative_helpers: Creative format parsing and asset conversion
- activity_helpers: Tool activity logging and tracking
- enum_helpers: Re-exported from src.core.enum_helpers (zero project imports, safe from circular deps)
"""

from typing import TYPE_CHECKING

from src.core.enum_helpers import enum_value
from src.core.helpers.activity_helpers import log_tool_activity
from src.core.helpers.creative_helpers import (
    MEDIA_ASSET_FALLBACK_IDS,
    MEDIA_ASSET_TYPES,
    _detect_snippet_type,
    _extract_format_namespace,
    _normalize_format_value,
    _validate_creative_assets,
    extract_click_url,
    extract_impression_tracker_url,
    unidentified_url_asset_reason,
    url_asset_identification,
)

if TYPE_CHECKING:
    from src.core.helpers.adapter_helpers import get_adapter as get_adapter


def __getattr__(name: str) -> object:
    # Pricing helpers are also imported while adapter classes are initializing.
    if name == "get_adapter":
        from src.core.helpers.adapter_helpers import get_adapter

        return get_adapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "get_adapter",
    "log_tool_activity",
    "enum_value",
    "_extract_format_namespace",
    "_normalize_format_value",
    "_validate_creative_assets",
    "_detect_snippet_type",
    # URL extraction helpers
    "extract_click_url",
    "extract_impression_tracker_url",
    "url_asset_identification",
    "unidentified_url_asset_reason",
    # Constants
    "MEDIA_ASSET_TYPES",
    "MEDIA_ASSET_FALLBACK_IDS",
]
