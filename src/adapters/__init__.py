"""The adapters: one module per ad server, each exposing ``ID``, ``Adapter`` and ``Settings``.

``ADAPTERS`` is the registry, built from the modules and keyed by each module's ``ID``. The
factory's lookup in it is the one place a stored ``adapter_type`` becomes an adapter
(``src/core/adapter_factory.py``).
"""

from dataclasses import dataclass
from typing import Any

from . import gam, mock
from .base import AdapterCapabilities as AdapterCapabilities
from .base import AdapterModule as AdapterModule
from .base import AdapterSettings as AdapterSettings
from .base import AdServerAdapter as AdServerAdapter
from .base import BaseProductConfig as BaseProductConfig
from .base import TargetingCapabilities as TargetingCapabilities

ADAPTERS: dict[str, AdapterModule[Any]] = {module.ID: module for module in (gam, mock)}


@dataclass
class AdapterSchemas:
    """Container for an adapter's schema classes and capabilities."""

    connection_config: type[AdapterSettings] | None
    product_config: type[BaseProductConfig] | None
    capabilities: AdapterCapabilities | None


def get_adapter_schemas(adapter_type: str) -> AdapterSchemas | None:
    """Get schemas for an adapter type.

    Args:
        adapter_type: The adapter module's ``ID``

    Returns:
        AdapterSchemas if adapter exists, None otherwise
    """
    module = ADAPTERS.get(adapter_type)
    if module is None:
        return None
    return AdapterSchemas(
        connection_config=module.Settings,
        product_config=module.Adapter.product_config_class,
        capabilities=module.Adapter.capabilities,
    )
