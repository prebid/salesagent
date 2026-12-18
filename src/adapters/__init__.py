# from .xandr import XandrAdapter  # Temporarily disabled - needs schema updates
from dataclasses import dataclass

from src.core.adapter_id import AdapterId, is_adapter_id

from .base import AdapterCapabilities as AdapterCapabilities
from .base import AdServerAdapter as AdServerAdapter
from .base import BaseConnectionConfig as BaseConnectionConfig
from .base import BaseProductConfig as BaseProductConfig
from .base import TargetingCapabilities as TargetingCapabilities
from .google_ad_manager import GoogleAdManager as GAMAdapter
from .mock_ad_server import MockAdServer as MockAdapter

# Each adapter class under its own id, the one spelling a record names it by. Each is an
# ad-server adapter; ``creative_engine`` left it because CreativeEngineAdapter is not one (#2523).
ADAPTER_REGISTRY: dict[AdapterId, type[AdServerAdapter]] = {cls.id: cls for cls in (GAMAdapter, MockAdapter)}


@dataclass
class AdapterSchemas:
    """Container for an adapter's schema classes and capabilities."""

    connection_config: type[BaseConnectionConfig] | None
    product_config: type[BaseProductConfig] | None
    capabilities: AdapterCapabilities | None


def get_adapter_schemas(adapter_type: str) -> AdapterSchemas | None:
    """Get schemas for an adapter type.

    Args:
        adapter_type: The adapter id (``AdServerAdapter.id``)

    Returns:
        AdapterSchemas if adapter exists, None otherwise
    """
    if not is_adapter_id(adapter_type):
        return None
    adapter_class = ADAPTER_REGISTRY[adapter_type]

    # Get schemas from class attributes
    return AdapterSchemas(
        connection_config=getattr(adapter_class, "connection_config_class", None),
        product_config=getattr(adapter_class, "product_config_class", None),
        capabilities=getattr(adapter_class, "capabilities", None),
    )
