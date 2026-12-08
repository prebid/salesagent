# from .xandr import XandrAdapter  # Temporarily disabled - needs schema updates
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.adapter_types import ConnectionConfig
    from src.core.resolved_identity import ResolvedIdentity

from src.core.exceptions import AdCPConfigurationError

from .base import AdapterCapabilities as AdapterCapabilities
from .base import AdServerAdapter as AdServerAdapter
from .base import BaseConnectionConfig as BaseConnectionConfig
from .base import BaseProductConfig as BaseProductConfig
from .base import TargetingCapabilities as TargetingCapabilities
from .broadstreet import BroadstreetAdapter as BroadstreetAdapter
from .google_ad_manager import GoogleAdManager as GAMAdapter
from .kevel import Kevel as KevelAdapter
from .mock_ad_server import MockAdServer as MockAdapter
from .triton_digital import TritonDigital as TritonAdapter

# The classes own canonical keys and aliases; all lookup paths share this view.
ADAPTER_REGISTRY: Mapping[str, type[AdServerAdapter]] = MappingProxyType(
    {
        key: adapter
        for adapter in (GAMAdapter, MockAdapter, KevelAdapter, TritonAdapter, BroadstreetAdapter)
        for key in (adapter.key, *adapter.aliases)
    }
)


@dataclass
class AdapterSchemas:
    """Container for an adapter's schema classes and capabilities."""

    connection_config: type[BaseConnectionConfig] | None
    product_config: type[BaseProductConfig] | None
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
        connection_config=getattr(adapter_class, "connection_config_class", None),
        product_config=getattr(adapter_class, "product_config_class", None),
        capabilities=replace(
            adapter_class.capabilities, supported_pricing_models=sorted(adapter_class.get_supported_pricing_models())
        ),
    )


def get_adapter(adapter_type: str, config: dict, principal):
    """Factory function to get the appropriate adapter instance."""
    adapter_class = ADAPTER_REGISTRY.get(adapter_type.lower())
    if not adapter_class:
        raise AdCPConfigurationError()
    return adapter_class(config, principal)


def _adapter_from_connection_config(
    adapter_key: str,
    config: ConnectionConfig,
    *,
    identity: ResolvedIdentity,
    advertiser_id: str | None = None,
) -> AdServerAdapter:
    """Normally construct the selected class with only core's supplied binding."""
    return get_adapter_class(adapter_key).from_connection_config(config, identity=identity, advertiser_id=advertiser_id)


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
