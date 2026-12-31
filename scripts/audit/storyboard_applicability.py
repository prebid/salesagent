"""Evaluate storyboard capability predicates against the default mock seller."""

from __future__ import annotations

import json
from functools import cache
from typing import Any

from scripts.audit.storyboard_spec import CapabilityGate, capability_predicate


@cache
def reference_capabilities() -> dict[str, Any]:
    """Build the runner's default seller without tenant, portfolio or signing-key reads.

    Keep imports lazy so reading the pin and refreshing the snapshot still work
    without initializing the application. SDK defaults are part of the wire document.
    """
    from src.adapters import get_adapter_class
    from src.core.schemas import GetAdcpCapabilitiesResponse
    from src.core.schemas.capability_declarations import (
        DEFAULT_SPECIALISMS,
        DEFAULT_SUPPORTED_PROTOCOLS,
        CapabilityDeclarations,
    )
    from src.core.tenant_context import TenantContext
    from src.services.seller_capabilities import _build_account_block, _build_adcp_block, build_media_buy_capabilities

    tenant = TenantContext(tenant_id="storyboard", virtual_host="storyboard.adcp.test", account_sandbox=True)
    declarations = CapabilityDeclarations.from_tenant(tenant.capability_declarations)
    adapter = get_adapter_class("mock")
    response = GetAdcpCapabilitiesResponse(
        adcp=_build_adcp_block(tenant),
        account=_build_account_block(tenant),
        supported_protocols=declarations.emitted_supported_protocols(DEFAULT_SUPPORTED_PROTOCOLS),
        specialisms=declarations.emitted_specialisms(DEFAULT_SPECIALISMS),
        measurement=declarations.measurement,
        experimental_features=declarations.emitted_experimental_features(),
        media_buy=build_media_buy_capabilities(
            tenant=tenant,
            adapter=adapter,
            targeting_caps=adapter.get_targeting_capabilities(),
            declarations=declarations,
            portfolio=None,
            supported_pricing_models=None,
        ),
    )
    return response.model_dump(mode="json", exclude_none=True)


def _matches(actual: Any, matcher: str, expected: Any) -> bool:
    if matcher == "present":
        return (actual is not None) is expected
    if matcher == "equals":
        return actual is not None and type(actual) is type(expected) and actual == expected
    if not isinstance(actual, list):
        return False
    contains = any(type(item) is type(expected) and item == expected for item in actual)
    return contains if matcher == "contains" else not contains


def evaluate(gate: CapabilityGate) -> tuple[bool | None, str]:
    """Distinguish an omitted capability from data unavailable to this audit."""
    from src.core.schemas import GetAdcpCapabilitiesResponse

    path, matcher, expected = gate
    predicate = capability_predicate(gate)
    parts = path.split(".")
    if parts[0] not in GetAdcpCapabilitiesResponse.model_fields or any(
        path == prefix or path.startswith(prefix + ".")
        for prefix in (
            "identity",
            "request_signing",
            "webhook_signing",
            "media_buy.portfolio",
            "media_buy.supported_pricing_models",
        )
    ):
        return None, f"{predicate} (unresolved offline)"
    actual: Any = reference_capabilities()
    for key in parts:
        actual = actual.get(key) if isinstance(actual, dict) else None
    declared = "absent" if actual is None else json.dumps(actual, sort_keys=True)
    return _matches(actual, matcher, expected), f"{predicate} (declared {declared})"
