"""ProductEnv — unit test environment for _get_products_impl.

Patches: ProductUoW, convert_product_model_to_schema, offered_products, PolicyCheckService,
         generate_variants_for_brief, DynamicPricingService, get_factory (ranking),
         resolve_property_list, seller_adapter_classes.

Usage::

    async def test_something(self):
        with ProductEnv() as env:
            env.add_product(product_id="prod_001", name="Display Ad")
            response = await env.call_impl(brief="display ads")
            assert len(response.products) == 1

Available mocks via env.mock:
    "uow"                  -- ProductUoW class mock
    "convert"              -- convert_product_model_to_schema mock (identity)
    "offered"              -- offered_products mock (offers every product it is given)
    "policy_service"       -- PolicyCheckService class mock
    "dynamic_variants"     -- generate_variants_for_brief AsyncMock
    "ranking_factory"      -- get_factory mock (AI ranking)
    "dynamic_pricing"      -- DynamicPricingService class mock
    "resolve_property_list" -- resolve_property_list AsyncMock
    "adapter_classes"      -- seller_adapter_classes mock (each connection's adapter class)
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

from src.core.database.repositories.product import OfferedProduct
from src.core.product_conversion import default_reporting_capabilities
from src.core.schemas import Product
from tests.factories.product import PricingOptionRequestFactory, default_publisher_properties
from tests.harness._base import BaseTestEnv
from tests.harness._mixins import ProductMixin

#: The factory's baseline, not a hand-written twin of it. The one delta against the
#: literal this replaced is ``max_bid: False``, which is ``CpmPricingOption``'s OWN
#: default surfaced by the dump (it defaults to ``False``, not ``None``, so
#: ``exclude_none`` keeps it) — measured: the ``Product`` built from either dict
#: round-trips identically.
_DEFAULT_PRICING_OPTION = PricingOptionRequestFactory.payload()


def _make_product(
    product_id: str = "prod_001",
    name: str = "Test Product",
    description: str = "A test product",
    format_ids: list[dict[str, str]] | None = None,
    delivery_type: str = "guaranteed",
    pricing_options: list[dict[str, Any]] | None = None,
    allowed_principal_ids: list[str] | None = None,
    channels: list[str] | None = None,
    delivery_measurement: dict[str, str] | None = None,
    publisher_properties: list[dict[str, Any]] | None = None,
    estimated_exposures: int | None = None,
    reporting_capabilities: Any | None = None,
    **extra: Any,
) -> Product:
    """Build a Product schema instance for unit testing.

    ``reporting_capabilities`` is required by core/product.json and carries no default on
    the wire model, so the harness supplies the same value production's row-to-model read
    supplies for a row that stores NULL — asked of ``default_reporting_capabilities``
    rather than restated here, so a harness product cannot drift from a converted one.
    """
    return Product(
        reporting_capabilities=reporting_capabilities or default_reporting_capabilities(),
        product_id=product_id,
        name=name,
        description=description,
        format_ids=format_ids or [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
        delivery_type=delivery_type,
        pricing_options=pricing_options or [_DEFAULT_PRICING_OPTION],
        allowed_principal_ids=allowed_principal_ids,
        channels=channels or [],
        delivery_measurement=delivery_measurement or {"provider": "publisher"},
        publisher_properties=publisher_properties or default_publisher_properties(),
        estimated_exposures=estimated_exposures,
        **extra,
    )


@dataclass(frozen=True)
class StoredProductRow:
    """The stored row a mocked catalog hands ``get_products`` in place of a database ``Product``.

    It names its connection, as every stored product does (RFC #2529 §3), and carries the
    schema Product the mocked conversion returns for it.
    """

    product: Product
    connection_id: str = "unit_connection"

    @property
    def product_id(self) -> str:
        return self.product.product_id


def offered_row(product: Product) -> OfferedProduct:
    """*product* offered as a stored row on a connection, with the publisher_properties it carries."""
    return OfferedProduct(StoredProductRow(product), product.publisher_properties)


class ProductEnv(ProductMixin, BaseTestEnv):
    """Unit test environment for _get_products_impl.

    All dependencies mocked. Fast, isolated.

    Fluent API (from ProductMixin):
        set_policy_approved()            -- policy check returns approved
        set_policy_blocked(reason)       -- policy check returns blocked
        set_dynamic_variants(variants)   -- configure dynamic variant generation
        set_property_list(ids)           -- configure property list resolver
        set_ranking_disabled()           -- disable AI ranking
        call_impl(brief, **kw)           -- call _get_products_impl

    Unit-only API:
        add_product(...)                 -- add a Product schema to the UoW repo
    """

    MODULE = "src.core.tools.products"
    EXTERNAL_PATCHES = {
        "uow": "src.core.database.repositories.uow.ProductUoW",
        "convert": f"{MODULE}.convert_product_model_to_schema",
        "offered": f"{MODULE}.offered_products",
        "policy_service": f"{MODULE}.PolicyCheckService",
        "dynamic_variants": "src.services.dynamic_products.generate_variants_for_brief",
        "ranking_factory": "src.services.ai.factory.get_factory",
        "dynamic_pricing": "src.services.dynamic_pricing_service.DynamicPricingService",
        "resolve_property_list": "src.core.property_list_resolver.resolve_property_list",
        "adapter_classes": f"{MODULE}.seller_adapter_classes",
    }

    ASYNC_PATCHES = {"dynamic_variants", "resolve_property_list"}

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._products: list[Product] = []
        self._uow_instance: MagicMock | None = None

    def _configure_mocks(self) -> None:
        # UoW: context manager with product repository
        self._uow_instance = MagicMock()
        self._uow_instance.products = MagicMock()
        self._uow_instance.list_offered.return_value = []
        self._uow_instance.__enter__ = MagicMock(return_value=self._uow_instance)
        self._uow_instance.__exit__ = MagicMock(return_value=False)
        self.mock["uow"].return_value = self._uow_instance

        # Convert: the stored row's schema Product. The products here are already schema
        # Products, so every one is offered, as a stored row on a connection, with the
        # publisher_properties it carries.
        self.mock["convert"].side_effect = lambda row, **kw: row.product
        self.mock["offered"].side_effect = lambda products, _refs: [offered_row(p) for p in products]

        # Adapter classes: every connection's is one mock class with supported pricing models
        mock_adapter = MagicMock()
        mock_adapter.get_supported_pricing_models.return_value = ["cpm", "cpc", "flat_rate"]
        self.mock["adapter_classes"].return_value = defaultdict(lambda: mock_adapter)

        # Product mixin defaults (policy, variants, pricing, ranking, property list)
        self._configure_product_mocks()

    def add_product(
        self,
        product_id: str = "prod_001",
        name: str = "Test Product",
        description: str = "A test product",
        format_ids: list[dict[str, str]] | None = None,
        delivery_type: str = "guaranteed",
        pricing_options: list[dict[str, Any]] | None = None,
        allowed_principal_ids: list[str] | None = None,
        channels: list[str] | None = None,
        delivery_measurement: dict[str, str] | None = None,
        publisher_properties: list[dict[str, Any]] | None = None,
        estimated_exposures: int | None = None,
        **extra: Any,
    ) -> Product:
        """Add a Product schema instance to the UoW repository.

        Returns the Product for further customization.
        """
        product = _make_product(
            product_id=product_id,
            name=name,
            description=description,
            format_ids=format_ids,
            delivery_type=delivery_type,
            pricing_options=pricing_options,
            allowed_principal_ids=allowed_principal_ids,
            channels=channels,
            delivery_measurement=delivery_measurement,
            publisher_properties=publisher_properties,
            estimated_exposures=estimated_exposures,
            **extra,
        )
        self._products.append(product)

        # Update UoW repo mock
        if self._uow_instance is not None:
            self._uow_instance.list_offered.return_value = [offered_row(p) for p in self._products]

        return product
