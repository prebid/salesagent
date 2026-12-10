"""Resolve adapter-owned catalog references when the seller binds a product."""

from sqlalchemy.orm import Session

from src.adapters.onboarding import is_gam_adapter
from src.core.database.models import AdapterConfig, Product
from src.core.database.repositories.connection import ConnectionRepository
from src.core.database.repositories.gam_inventory import mapped_product_inventory


def product_inventory(session: Session, product: Product, connection: AdapterConfig) -> dict[str, list[str]]:
    """Only GAM resolves its product mappings against the synchronized GAM inventory."""
    if not is_gam_adapter(connection.adapter_type):
        return {}
    if connection.connection_id != product.tenant_id:
        # Legacy GAM inventory is keyed by tenant and cannot identify a second network.
        owners = ConnectionRepository(session, product.tenant_id).configured_adapters()
        if any(other != connection.connection_id and is_gam_adapter(key) for other, key in owners.items()):
            return {}
    return mapped_product_inventory(session, product)
