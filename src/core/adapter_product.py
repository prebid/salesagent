"""Caller-owned product values for the legacy adapter booking interface.

This leaf carries existing configuration, not the native adapter product contract.
It imports neither adapters nor persistence, so repositories and adapters share it
without an import cycle.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LegacyProductInputs:
    """One product's copied configuration and delivery type at booking time."""

    product_id: str
    delivery_type: str
    implementation_config: dict[str, Any]
