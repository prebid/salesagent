"""The Google Ad Manager (GAM) adapter.

The package is the adapter's interface (``AdapterModule``): ``ID``, ``Adapter`` and ``Settings``.
Its internals:

- adapter: the ``Adapter`` class, which orchestrates the managers
- auth: Authentication and OAuth credential management
- client: API client initialization and management
- managers: Core business logic managers (orders, line items, creatives, targeting)
- utils: Shared utilities and helpers
"""

from typing import Final

ID: Final = "google_ad_manager"

from .adapter import Adapter  # noqa: E402
from .auth import GAMAuthManager  # noqa: E402
from .client import GAMClientManager  # noqa: E402
from .managers import (  # noqa: E402
    GAMCreativesManager,
    GAMOrdersManager,
    GAMTargetingManager,
)
from .settings import Settings, seller_settings  # noqa: E402

__all__ = [
    "ID",
    "Adapter",
    "Settings",
    "seller_settings",
    "GAMAuthManager",
    "GAMClientManager",
    "GAMCreativesManager",
    "GAMOrdersManager",
    "GAMTargetingManager",
]
