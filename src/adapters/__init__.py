"""The adapters: one module per ad server, each exposing ``ID``, ``Adapter`` and ``Settings``.

``ADAPTERS`` is the registry, built from the modules and keyed by each module's ``ID``. The
factory's lookup in it is the one place a stored ``adapter_type`` becomes an adapter
(``src/core/adapter_factory.py``).
"""

from typing import Any

from . import gam, mock
from .base import AdapterCapabilities as AdapterCapabilities
from .base import AdapterModule as AdapterModule
from .base import AdapterSettings as AdapterSettings
from .base import AdServerAdapter as AdServerAdapter
from .base import BaseProductConfig as BaseProductConfig
from .base import TargetingCapabilities as TargetingCapabilities

ADAPTERS: dict[str, AdapterModule[Any]] = {module.ID: module for module in (gam, mock)}
