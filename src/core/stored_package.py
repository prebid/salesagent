"""Seller-owned package terms used to construct the update response."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StoredPackage:
    package_id: str
    paused: bool
    product_id: str | None
    budget: float | None
