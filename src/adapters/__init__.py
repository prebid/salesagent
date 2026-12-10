from __future__ import annotations

from collections.abc import Mapping

# from .xandr import XandrAdapter  # Temporarily disabled - needs schema updates
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic_core import PydanticCustomError

from src.adapters.mock_operations import SimulationSource
from src.core.adapter_types import AdServerConnection, ConnectionConfig, ProductConfig

if TYPE_CHECKING:
    from src.core.resolved_identity import ResolvedIdentity
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.core.exceptions import AdCPConfigurationError

from .base import AdapterCapabilities as AdapterCapabilities
from .base import AdServerAdapter as AdServerAdapter
from .base import BaseConnectionConfig as BaseConnectionConfig
from .base import BaseProductConfig as BaseProductConfig
from .base import TargetingCapabilities as TargetingCapabilities
from .broadstreet import BroadstreetAdapter
from .google_ad_manager import GoogleAdManager as GAMAdapter
from .kevel import Kevel as KevelAdapter
from .mock_ad_server import MockAdServer as MockAdapter
from .triton_digital import TritonDigital as TritonAdapter

# Map of adapter type strings to adapter classes
ADAPTER_REGISTRY: Mapping[str, type[AdServerAdapter[Any]]] = MappingProxyType(
    {
        "gam": GAMAdapter,
        "google_ad_manager": GAMAdapter,
        "broadstreet": BroadstreetAdapter,
        "kevel": KevelAdapter,
        "mock": MockAdapter,
        "triton": TritonAdapter,
        "triton_digital": TritonAdapter,
        # 'xandr': XandrAdapter,
        # 'microsoft_monetize': XandrAdapter
    }
)


def principal_mapping_names(adapter: str) -> tuple[str, ...]:
    """The canonical advertiser namespace first, followed by its registered aliases."""
    selected = ADAPTER_REGISTRY.get(adapter.lower())
    if selected is None:
        return ()
    key = selected.adapter_name
    return (key, *(alias for alias, provider in ADAPTER_REGISTRY.items() if provider is selected and alias != key))


_PRINCIPAL_DOCUMENT = TypeAdapter(dict[str, JsonValue])
_LEGACY_ADVERTISER_ID: TypeAdapter[str | int] = TypeAdapter(str | int)


def normalize_principal_mappings(document: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Validate registered vendor documents and preserve historical flat advertiser IDs."""
    normalized: dict[str, JsonValue] = {}
    for name, provider in ADAPTER_REGISTRY.items():
        value = document.get(name)
        if value is not None:
            mapping = _PRINCIPAL_DOCUMENT.validate_python(value, strict=True)
            canonical = provider.adapter_name
            if canonical == name or canonical not in normalized:
                normalized[canonical] = mapping
        legacy = f"{name}_advertiser_id"
        identifier = document.get(legacy)
        if identifier is not None:
            normalized[legacy] = _LEGACY_ADVERTISER_ID.validate_python(identifier, strict=True)
    if not any(normalized.values()):
        raise PydanticCustomError("minProperties", "At least one platform mapping is required")
    return normalized


@dataclass
class AdapterSchemas:
    """Container for an adapter's schema classes and capabilities."""

    connection_config: type[ConnectionConfig] | None
    product_config: type[ProductConfig] | None
    capabilities: AdapterCapabilities | None


def get_adapter_schemas(adapter_type: str) -> AdapterSchemas | None:
    """Get schemas for an adapter type.

    Args:
        adapter_type: The adapter type identifier (e.g., "mock", "google_ad_manager")

    Returns:
        AdapterSchemas if adapter exists, None otherwise
    """
    adapter_class = ADAPTER_REGISTRY.get(adapter_type.lower())
    if not adapter_class:
        return None

    # Get schemas from class attributes
    return AdapterSchemas(
        connection_config=adapter_class.connection_config_class,
        product_config=adapter_class.product_config_class,
        capabilities=adapter_class.capabilities,
    )


def decode_connection_config(
    adapter_key: str, config_document: Mapping[str, object] | None, legacy_values: Mapping[str, object]
) -> tuple[str, ConnectionConfig]:
    """The one registry normalization for stored legacy columns and canonical documents."""
    selected = get_adapter_class(adapter_key)
    key = selected.adapter_name
    schema = selected.connection_config_class
    if schema is None:
        raise AdCPConfigurationError(field="connection_config")
    document = dict(config_document or {})
    # These are legacy seller policy/enablement fields, not executor inputs.
    for field in ("manual_approval_required", "manual_approval_operations", "enabled"):
        document.pop(field, None)
    if key == "google_ad_manager":
        names = {
            "network_code": "gam_network_code",
            "trafficker_id": "gam_trafficker_id",
            "auth_method": "gam_auth_method",
            "encrypted_refresh_token": "gam_refresh_token",
            "encrypted_service_account_json": "gam_service_account_json",
            "network_time_zone": "gam_network_timezone",
            "network_currency_code": "gam_network_currency",
            "secondary_currency_codes": "gam_secondary_currencies",
            "order_name_template": "gam_order_name_template",
            "line_item_name_template": "gam_line_item_name_template",
            "axe_include_key": "axe_include_key",
            "axe_exclude_key": "axe_exclude_key",
            "axe_macro_key": "axe_macro_key",
            "custom_targeting_keys": "custom_targeting_keys",
        }
        values = {
            name: legacy_values[column]
            for name, column in names.items()
            if column in legacy_values and legacy_values[column] is not None
        }
        values.update(document)
    else:
        field_maps = {
            "kevel": {"network_id": "kevel_network_id", "api_key": "kevel_api_key"},
            "triton": {"station_id": "triton_station_id", "auth_token": "triton_api_key"},
        }
        values = {
            name: legacy_values[column]
            for name, column in field_maps.get(key, {}).items()
            if column in legacy_values and legacy_values[column] is not None
        }
        values.update(document)
    try:
        return key, schema.model_validate(values)
    except ValidationError as fault:
        # Seller configuration is CONFIGURATION_ERROR, never a buyer DTO refusal.
        raise AdCPConfigurationError(field=str(fault.errors()[0]["loc"][0]), internal_detail=fault) from fault


def get_adapter_class(adapter_type: str) -> type[AdServerAdapter]:
    """Get the adapter class for a given adapter type."""
    adapter_class = ADAPTER_REGISTRY.get(adapter_type.lower())
    if not adapter_class:
        raise AdCPConfigurationError()
    return adapter_class


def get_adapter_default_channels(adapter_type: str | None) -> list[str]:
    """Get default advertising channels for an adapter type.

    Default channels are defined on each adapter class's default_channels attribute.

    Args:
        adapter_type: Adapter type name (e.g., "google_ad_manager", "mock", "kevel", "triton"),
            or ``None`` for a tenant with no ad server configured, which has no defaults.

    Returns:
        List of default channel names for the adapter; empty when none is configured.
    """
    adapter_class = ADAPTER_REGISTRY.get(adapter_type) if adapter_type else None
    if adapter_class and hasattr(adapter_class, "default_channels"):
        return adapter_class.default_channels
    return []


def get_adapter_default_delivery_measurement(adapter_type: str) -> dict[str, str]:
    """Get default delivery_measurement for an adapter type.

    Per AdCP spec, delivery_measurement is REQUIRED on all products.
    This function returns the adapter-specific default when a product
    does not have delivery_measurement configured.

    Args:
        adapter_type: Adapter type name (e.g., "google_ad_manager", "mock")

    Returns:
        Dict with at least "provider" key for the adapter's default measurement.
    """
    adapter_class = ADAPTER_REGISTRY.get(adapter_type)
    if adapter_class and hasattr(adapter_class, "default_delivery_measurement"):
        return adapter_class.default_delivery_measurement
    return {"provider": "publisher"}


def get_adapter(
    identity: ResolvedIdentity, connection: AdServerConnection, *, simulation_source: SimulationSource | None
) -> AdServerAdapter[Any]:
    """Construct only the requested caller-read connection, or its sandbox simulator."""
    from src.adapters.mock_ad_server import MockConnectionConfig

    adapter: AdServerAdapter[Any]
    if connection.tenant_id != identity.tenant_id:
        raise AdCPConfigurationError(field="connection_id")
    from functools import partial

    from src.adapters.sandbox import SandboxAdapter

    selected = get_adapter_class(connection.adapter_key)
    config = connection.config
    simulator = None
    if selected is MockAdapter or identity.in_sandbox:
        simulation = config if isinstance(config, MockConnectionConfig) else MockConnectionConfig()
        simulator_class = MockAdapter if selected is MockAdapter else SandboxAdapter
        simulator = simulator_class(
            {"test_behavior": simulation.test_behavior},
            identity.principal,
            tenant_id=identity.tenant_id,
            order_name_template=(
                config.order_name_template
                if isinstance(config, GAMConnectionConfig)
                else identity.tenant.order_name_template
            ),
            tenant_ai_config=identity.tenant.ai_config,
            simulation_source=simulation_source,
        )
        simulator.connection_id = connection.connection_id
        simulator.advertiser_id = (
            identity.account.account_id
            if identity.in_sandbox and identity.account is not None
            else identity.principal.get_adapter_id(connection.adapter_key)
        )
        if selected is MockAdapter:
            return simulator
    if isinstance(simulator, SandboxAdapter) and selected is GAMAdapter:
        from src.adapters.gam.buy_plan import plan_gam_buy
        from src.adapters.gam.creative_plan import plan_gam_creatives
        from src.adapters.gam.managers.targeting import GAMTargetingManager
        from src.adapters.gam.update_execution import plan_update

        if not isinstance(config, GAMConnectionConfig):
            raise AdCPConfigurationError(field="connection_config")
        manager = GAMTargetingManager(
            identity.tenant_id,
            targeting_config={
                "custom_targeting_keys": config.custom_targeting_keys,
                "axe_include_key": config.axe_include_key,
                "axe_exclude_key": config.axe_exclude_key,
                "axe_macro_key": config.axe_macro_key,
            },
        )
        simulator._bind_planners(
            capabilities=selected.capabilities,
            buy=partial(plan_gam_buy, config=config, manager=manager),
            update=partial(plan_update, time_zone=config.network_time_zone),
            creatives=plan_gam_creatives,
        )
        return simulator
    if selected is GAMAdapter:
        if not isinstance(config, GAMConnectionConfig) or config.network_code is None:
            raise AdCPConfigurationError(field="connection_config")
        credential_name, credential = config.execution_credential()
        adapter = GAMAdapter(
            {credential_name: credential},
            identity.principal,
            network_code=config.network_code,
            advertiser_id=identity.principal.get_adapter_id(connection.adapter_key),
            trafficker_id=config.trafficker_id,
            tenant_id=identity.tenant_id,
            targeting_config={
                "axe_include_key": config.axe_include_key,
                "axe_exclude_key": config.axe_exclude_key,
                "axe_macro_key": config.axe_macro_key,
                "custom_targeting_keys": config.custom_targeting_keys,
            },
            naming_templates=(config.order_name_template, config.line_item_name_template),
            tenant_ai_config=identity.tenant.ai_config,
        )
        # Pure planning consumes only the facts saved during GAM onboarding.
        adapter._rfc_connection = config
        adapter.connection_id = connection.connection_id
        return adapter
    # Vendor constructors consume their declared connection fields. This is the
    # configuration edge, not a buyer DTO or a second dispatch/fallback registry.
    values = {name: getattr(config, name) for name in type(config).model_fields}
    adapter = selected(values, identity.principal, tenant_id=identity.tenant_id)
    adapter.connection_id = connection.connection_id
    if isinstance(simulator, SandboxAdapter):
        simulator._bind_planners(
            capabilities=selected.capabilities,
            buy=adapter.plan,
            update=adapter.plan_update,
            creatives=adapter.plan_creatives,
        )
        return simulator
    return adapter
