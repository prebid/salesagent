# from .xandr import XandrAdapter  # Temporarily disabled - needs schema updates
from dataclasses import dataclass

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

# Map of adapter type strings to adapter classes. Each is an ad-server adapter;
# ``creative_engine`` left it because CreativeEngineAdapter is not one (#2523).
ADAPTER_REGISTRY: dict[str, type[AdServerAdapter]] = {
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


#: Every ``adapter_type`` spelling the registry resolves to Google Ad Manager: the set a SQL
#: filter on ``adapter_config.adapter_type`` matches, lower-cased as the lookup is.
GAM_ADAPTER_TYPES: frozenset[str] = frozenset(name for name, cls in ADAPTER_REGISTRY.items() if cls is GAMAdapter)


def is_gam_adapter_type(adapter_type: str | None) -> bool:
    """Whether *adapter_type* names Google Ad Manager: the registry resolves it to the GAM class.

    The one answer to "is this record GAM", so ``gam`` and ``google_ad_manager`` agree
    everywhere, as they do where the adapter factory builds the adapter.
    """
    return adapter_type is not None and find_adapter_class(adapter_type) is GAMAdapter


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
    adapter_class = find_adapter_class(adapter_type)
    if not adapter_class:
        return None

    # Get schemas from class attributes
    return AdapterSchemas(
        connection_config=getattr(adapter_class, "connection_config_class", None),
        product_config=getattr(adapter_class, "product_config_class", None),
        capabilities=getattr(adapter_class, "capabilities", None),
    )


def find_adapter_class(adapter_type: str) -> type[AdServerAdapter] | None:
    """The adapter class the registry names for *adapter_type*, in any letter case, or None."""
    return ADAPTER_REGISTRY.get(adapter_type.lower())


def get_adapter_class(adapter_type: str) -> type[AdServerAdapter]:
    """Get the adapter class for a given adapter type."""
    adapter_class = find_adapter_class(adapter_type)
    if not adapter_class:
        raise AdCPConfigurationError(internal_detail=LookupError(f"adapter type {adapter_type!r} is not registered"))
    return adapter_class
