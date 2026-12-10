"""Adapter-owned product documents published in the seller catalog."""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict

from src.core.adapter_product import ProductAuthoringInputs


class _AdapterValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProductConfig(_AdapterValue):
    """Base for the registered adapter's typed product document."""

    @classmethod
    def from_product_terms(cls, values: dict[str, Any], product: ProductAuthoringInputs) -> Self:
        """Materialize this adapter’s configuration when a seller binds a product."""
        return cls.model_validate(values)

    @property
    def requires_booking_review(self) -> bool:
        """Seller review policy carried by this product configuration."""
        return False
