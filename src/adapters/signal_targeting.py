"""Resolve signal activation keys into GAM booking targeting.

This is the shared adapter-boundary helper for signal-to-targeting conversion. The
service layer hands it a tenant adapter-config record and activation keys; it reads
the key mapping from either the legacy columns or the typed settings document used
by #3005, and builds the GAM criterion that booking reads. Adapter internals stay
here instead of in the dynamic-products service and the GAM adapter.
"""

from __future__ import annotations

import copy


def targeting_settings_from_adapter_config(adapter_config: object | None) -> tuple[dict[str, str], str | None]:
    """Return ``(custom_targeting_keys, axe_include_key)`` for *adapter_config*.

    Accepts both the pre-#3005 columns (``custom_targeting_keys``,
    ``axe_include_key``) and the #3005 settings document
    (``custom_targeting_key_ids``, ``axe_include_key`` inside ``config_json``).
    """
    if adapter_config is None:
        return {}, None

    settings = getattr(adapter_config, "config_json", None) or {}
    mapping: object = None
    axe_include_key: object = None
    if isinstance(settings, dict):
        mapping = settings.get("custom_targeting_key_ids") or settings.get("custom_targeting_keys")
        axe_include_key = settings.get("axe_include_key")
    else:
        mapping = getattr(settings, "custom_targeting_key_ids", None) or getattr(
            settings, "custom_targeting_keys", None
        )
        axe_include_key = getattr(settings, "axe_include_key", None)

    if not mapping:
        legacy_mapping = getattr(adapter_config, "custom_targeting_keys", None)
        if isinstance(legacy_mapping, dict):
            mapping = legacy_mapping
    if axe_include_key is None:
        axe_include_key = getattr(adapter_config, "axe_include_key", None)

    key_map = {str(key): str(value) for key, value in mapping.items()} if isinstance(mapping, dict) else {}
    return key_map, axe_include_key if isinstance(axe_include_key, str) and axe_include_key else None


def numeric_gam_key_id(value: object) -> int | None:
    """A positive GAM custom targeting key ID, or None when *value* is not one."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdecimal() and int(text) > 0:
            return int(text)
    return None


def activation_criterion(
    activation_key: dict,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
):
    """The GAM booking criterion for a signal activation key, or None when it names none.

    ``key_value`` names a custom targeting key (its numeric GAM key ID, or a key name in the
    tenant's synced ``custom_targeting_keys`` mapping) and a value name. ``segment_id`` targets
    the segment through the tenant's AXE include key.
    """
    from src.adapters.gam_implementation_config_schema import CustomCriterion

    kind = activation_key.get("type")
    mapping = targeting_key_ids or {}
    if kind == "key_value":
        key = activation_key.get("key")
        value = activation_key.get("value")
        if not isinstance(value, str) or not value:
            return None
        mapped = mapping.get(key) if isinstance(key, str) else None
        key_id = numeric_gam_key_id(mapped) if mapped is not None else numeric_gam_key_id(key)
        if key_id is None:
            return None
        return CustomCriterion(key_id=key_id, values=(value,))
    if kind == "segment_id":
        segment = activation_key.get("segment_id")
        if not isinstance(segment, str) or not segment:
            return None
        key_name = axe_include_key or "axe_include_segment"
        key_id = numeric_gam_key_id(mapping.get(key_name))
        if key_id is None:
            return None
        return CustomCriterion(key_id=key_id, values=(segment,))
    return None


def activation_key_can_target(
    activation_key: dict | None,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
) -> bool:
    """True when *activation_key* can be applied, or when there is no activation key."""
    if not activation_key:
        return True
    return activation_criterion(activation_key, targeting_key_ids, axe_include_key) is not None


def merge_activation_key_targeting(
    config: dict | None,
    activation_key: dict | None,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
) -> dict:
    """Copy *config* and AND the signal activation key into its ``custom_targeting_keys``.

    A template with inventory but no custom targeting otherwise books every variant against
    the whole template inventory, so variants for different signals target the same thing.
    """
    merged_config = copy.deepcopy(config or {})
    if not activation_key:
        return merged_config
    criterion = activation_criterion(activation_key, targeting_key_ids, axe_include_key)
    if criterion is None:
        return merged_config
    from pydantic import ValidationError

    from src.adapters.gam_implementation_config_schema import CustomTargeting

    try:
        stored = merged_config.get("custom_targeting_keys")
        current = CustomTargeting.from_stored(stored) if stored else CustomTargeting()
    except ValidationError:
        return merged_config
    if current.branches and all(criterion in branch for branch in current.branches):
        return merged_config
    merged = current & CustomTargeting(branches=((criterion,),))
    merged_config["custom_targeting_keys"] = merged.to_stored()
    return merged_config
