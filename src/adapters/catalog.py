"""Resolve adapter-owned catalog references when the seller binds a product."""

from sqlalchemy.orm import Session

from src.adapters import GAMAdapter, get_adapter_class
from src.core.database.models import AdapterConfig, Product
from src.core.database.repositories.gam_inventory import mapped_product_inventory


def product_inventory(session: Session, product: Product, connection: AdapterConfig) -> dict[str, list[str]]:
    """Only GAM resolves its product mappings against the synchronized GAM inventory."""
    if get_adapter_class(connection.adapter_type) is GAMAdapter:
        return mapped_product_inventory(session, product, connection)
    return {}
