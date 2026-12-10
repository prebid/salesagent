"""Catalog configuration documents and their explicit connection memberships."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

if TYPE_CHECKING:
    from src.core.adapter_types import ProductConfig


@dataclass(frozen=True)
class ProductAuthoringInputs:
    """Published catalog terms available to the configuration schema when binding an empty document."""

    delivery_type: str
    format_ids: Sequence[Any] | None
    format_options: Sequence[Any] | None
    inventory: dict[str, list[str]] = field(default_factory=dict)
    seed_defaults: bool = False


@dataclass(frozen=True)
class ProductConnectionInputs:
    """Stored implementation documents keyed by their registered ad-server connection."""

    documents: dict[str, dict[str, Any]]
    review_connections: frozenset[str] = frozenset()

    @property
    def connection_ids(self) -> tuple[str, ...]:
        return tuple(self.documents)


class PublishedConnection(BaseModel):
    adapter_key: str
    document: dict[str, Any]
    review: bool


class PublishedOffer(BaseModel):
    """Publication payload stored only in product_versions; credentials stay on connections."""

    product: dict[str, Any]
    profile: dict[str, Any] | None
    pricing_options: list[dict[str, Any]]
    connections: dict[str, PublishedConnection]
    publisher_properties: list[dict[str, Any]]
    publisher_formats: list[dict[str, Any]]

    def config_for(self, connection_id: str, adapter_key: str) -> "ProductConfig":
        from src.core.errors.details import ConfigurationDetails
        from src.core.exceptions import AdCPConfigurationError

        membership = self.connections.get(connection_id)
        if membership is None:
            raise AdCPConfigurationError(
                field="product_config", details=ConfigurationDetails(product_id=self.product["product_id"])
            )
        return product_config_for(adapter_key, membership.document, published_adapter=membership.adapter_key)


def product_config_for(
    adapter_key: str,
    values: dict[str, Any],
    *,
    published_adapter: str | None = None,
    inherited: dict[str, Any] | None = None,
    authoring: ProductAuthoringInputs | None = None,
) -> "ProductConfig":
    """Read the registered adapter product document at its storage or execution boundary."""
    from src.adapters import get_adapter_class
    from src.core.exceptions import AdCPConfigurationError

    adapter = get_adapter_class(adapter_key)
    if published_adapter is not None and get_adapter_class(published_adapter) is not adapter:
        raise AdCPConfigurationError(field="product_config")
    model = adapter.product_config_class
    if model is None:
        raise AdCPConfigurationError(field="product_config")
    if authoring is not None and not values:
        authoring = replace(authoring, seed_defaults=True)
    if inherited:
        values = {**values, **{name: value for name, value in inherited.items() if name in model.model_fields}}
    return model.from_product_terms(values, authoring) if authoring is not None else model.model_validate(values)
