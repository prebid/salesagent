"""Detached inputs for the legacy delivery adapter methods.

The caller reads seller state on its unit; adapters only consume these values.
Final native reporting contracts remain owned by the shared adapter boundary.
"""

from dataclasses import dataclass
from datetime import datetime

from src.core.schemas import AdapterGetMediaBuyDeliveryResponse


@dataclass(frozen=True)
class MediaBuyDeliveryInputs:
    currency: str
    # One association per vendor line item, including multiple items for one package.
    package_line_item_ids: tuple[tuple[str, str], ...]
    simulated_response: AdapterGetMediaBuyDeliveryResponse | None


@dataclass(frozen=True)
class CachedLineItemStats:
    line_item_id: str
    stats_impressions: int | None
    stats_clicks: int | None
    cost_per_unit: float | None
    cost_type: str | None
    last_synced: datetime
    status: str
