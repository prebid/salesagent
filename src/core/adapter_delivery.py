"""Detached inputs for the legacy delivery adapter methods.

The caller reads seller state on its unit; adapters only consume these values.
Final native reporting contracts remain owned by the shared adapter boundary.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from src.core.schemas import AdapterGetMediaBuyDeliveryResponse
from src.core.stored_package import StoredPackage


@dataclass(frozen=True)
class StoredSimulationBuy:
    """The owner and pacing inputs a seller actually stored for a simulated report."""

    tenant_id: str
    principal_id: str
    account_id: str | None
    media_buy_id: str
    budget: Decimal | None
    start: datetime
    end: datetime
    packages: tuple[StoredPackage, ...]


@dataclass(frozen=True)
class MediaBuyDeliveryInputs:
    currency: str
    # One association per vendor line item, including multiple items for one package.
    package_line_item_ids: tuple[tuple[str, str], ...]
    simulated_response: AdapterGetMediaBuyDeliveryResponse | None
    stored_simulation: StoredSimulationBuy | None = None


@dataclass(frozen=True)
class CachedLineItemStats:
    line_item_id: str
    stats_impressions: int | None
    stats_clicks: int | None
    cost_per_unit: float | None
    cost_type: str | None
    last_synced: datetime
    status: str
