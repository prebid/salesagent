"""Catalog configuration documents and their explicit connection memberships."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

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


def product_config_for(
    adapter_key: str,
    values: dict[str, Any],
    *,
    inherited: dict[str, Any] | None = None,
    authoring: ProductAuthoringInputs | None = None,
) -> "ProductConfig":
    """Read the registered adapter product document at its storage or execution boundary."""
    from src.adapters import get_adapter_class
    from src.core.exceptions import AdCPConfigurationError

    model = get_adapter_class(adapter_key).product_config_class
    if model is None:
        raise AdCPConfigurationError(field="product_config")
    if authoring is not None and not values:
        authoring = replace(authoring, seed_defaults=True)
    if inherited:
        values = {**values, **{name: value for name, value in inherited.items() if name in model.model_fields}}
    return model.from_product_terms(values, authoring) if authoring is not None else model.model_validate(values)
