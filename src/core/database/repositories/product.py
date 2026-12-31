"""Product repository — tenant-scoped data access for products.

Core invariant: every query includes tenant_id in the WHERE clause. The tenant_id
is set at construction time and injected into all queries automatically.

"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from src.core.database.models import GAMInventory, InventoryProfile, Product, ProductInventoryMapping, Publisher, Tenant
from src.core.database.repositories.base import Repository
from src.core.format_satisfaction import FormatOptionsOutsideCommonIntersection, refuse_outside_common_intersection
from src.core.operator_errors import ProductNotFound
from src.core.publisher_format_catalog import PublisherCatalog, format_option_refusal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OfferedProduct:
    """A product buyers are offered, with the ``publisher_properties`` it names (#1845)."""

    product: Product
    publisher_properties: list[dict]


def offered_products(products: Iterable[Product], catalog: PublisherCatalog) -> list[OfferedProduct]:
    """The *products* buyers are offered: each naming a publisher that authorizes this agent.

    *catalog* is what the tenant's publishers' stored adagents.json files authorize now
    (``PublisherRepository.catalog``). AdCP 3.2.7 ``core/product.json`` requires
    ``publisher_properties`` with ``minItems: 1``, and each entry names the publisher whose
    adagents.json a buyer verifies the seller against
    (``governance/property/authorized-properties.mdx``), so a product resolving to none has no
    entry it can truthfully make. It is a seller-side configuration gap: logged, marked "Not
    offered to buyers" on the admin products page, and left out here, so every reader that
    goes through this function -- ``get_products``, the catalog, ``create_media_buy`` -- treats
    it as unknown.
    """
    offered = []
    for product in products:
        publisher_properties = product.resolve_publisher_properties(catalog.refs)
        refusal = offer_refusal(product, publisher_properties, catalog)
        if refusal is None:
            offered.append(OfferedProduct(product, publisher_properties))
        else:
            logger.warning("Product %s is not offered: %s", product.product_id, refusal)
    return offered


def offer_refusal(product: Product, publisher_properties: list[dict], catalog: PublisherCatalog) -> str | None:
    """Why buyers are not offered *product*, or ``None`` when they are.

    *publisher_properties* is what :meth:`Product.resolve_publisher_properties` resolved for it.
    A product is also withheld when a format option it references by
    ``{publisher_domain, format_option_id}`` does not resolve against a fresh publisher's
    ``formats[]`` it sells: ``core/product.json`` ``format_options`` makes an unresolved
    publisher format-option reference "fail closed" (``format_option_refusal``).
    """
    if not publisher_properties:
        return (
            "its property selection names no property a publisher's adagents.json authorizes this seller for. "
            "Add the publisher under Publishers and refresh it."
        )
    authored = product.inventory_profile.format_options if product.inventory_profile_id else None
    return format_option_refusal(authored or product.format_options, publisher_properties, catalog)


class ProductRepository(Repository):
    """Tenant-scoped data access for Product.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation — there is no way to query across tenants.

    Write methods add objects to the session but never commit — the Unit of Work
    handles commit/rollback at the boundary.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = ProductNotFound

    _IMMUTABLE_FIELDS: frozenset[str] = frozenset({"tenant_id", "product_id"})

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Single Product lookups
    # ------------------------------------------------------------------

    def get_by_id(self, product_id: str) -> Product | None:
        """Get a product by its ID within the tenant."""
        return self._session.scalars(
            select(Product).where(
                Product.tenant_id == self._tenant_id,
                Product.product_id == product_id,
            )
        ).first()

    def get_by_id_with_pricing(self, product_id: str) -> Product | None:
        """Get a product by ID with pricing_options eagerly loaded."""
        return self._session.scalars(
            select(Product)
            .options(joinedload(Product.pricing_options))
            .where(
                Product.tenant_id == self._tenant_id,
                Product.product_id == product_id,
            )
        ).first()

    def lock_for_pricing_repair(self, product_id: str) -> Product | None:
        """Load a product row under ``FOR UPDATE`` and reload its pricing options.

        A legacy variant with no pricing rows can be discovered by two app instances at
        once. Both would build the same pricing rows and the loser's commit would fail
        ``uq_pricing_options_option_id`` (#2291). The row lock serialises the repair: the
        second caller waits until the first commits, then reloads ``pricing_options`` and
        sees the rows the first inserted. Only the pricing relationship is refreshed, so
        other pending field changes made by the caller are kept.
        """
        stmt = (
            select(Product)
            .where(
                Product.tenant_id == self._tenant_id,
                Product.product_id == product_id,
            )
            .with_for_update()
        )
        product = self._session.scalars(stmt).first()
        if product is not None:
            self._session.expire(product, ["pricing_options"])
        return product

    # ------------------------------------------------------------------
    # List queries
    # ------------------------------------------------------------------

    def list_all(self) -> list[Product]:
        """Get all products for the tenant, ordered by product_id.

        Eagerly loads pricing_options and tenant to avoid N+1 queries.
        """
        stmt = (
            select(Product)
            .options(joinedload(Product.pricing_options), joinedload(Product.tenant))
            .where(Product.tenant_id == self._tenant_id)
            .order_by(Product.product_id)
        )
        return list(self._session.execute(stmt).unique().scalars().all())

    def list_dynamic_templates(self) -> list[Product]:
        """Live dynamic product templates for the tenant.

        A TEMPLATE, not a variant: ``is_dynamic`` marks the row the signals-driven
        variants are generated FROM, and the generated variants carry
        ``is_dynamic_variant`` instead. ``archived_at IS NULL`` keeps retired
        templates from producing new variants.

        Deliberately not ``list_all()`` filtered in Python: that query fetches every
        product for the tenant with two eager loads, so filtering afterwards would
        load the whole catalogue to find a handful of templates.
        """
        # The signals-registry query closes the thread's scoped session before variants
        # are built, so everything the generator reads from a template must be loaded
        # here: pricing_options are copied onto each variant, ``format_contract`` reads
        # ``inventory_profile`` (with its publisher selections) and
        # ``tenant.publishers[].format_options``, and the variant copies the template's
        # stored publisher selectors. A lazy load on any of them would raise
        # DetachedInstanceError (#2291).
        stmt = (
            select(Product)
            .options(
                selectinload(Product.pricing_options),
                selectinload(Product.publisher_selections),
                selectinload(Product.inventory_profile).selectinload(InventoryProfile.publisher_selections),
                selectinload(Product.tenant).selectinload(Tenant.publishers).selectinload(Publisher.format_options),
            )
            .where(
                Product.tenant_id == self._tenant_id,
                Product.is_dynamic.is_(True),
                Product.archived_at.is_(None),
            )
        )
        return list(self._session.scalars(stmt).all())

    def list_for_offer(self, product_ids: Collection[str] | None = None) -> list[Product]:
        """The tenant's products, or only *product_ids*, loaded for :func:`offered_products` and conversion.

        Pricing options, publisher selections (the product's and its inventory profile's),
        and the tenant with its publishers' format catalogs are loaded eagerly, ordered by
        product_id.
        """
        stmt = (
            select(Product)
            .options(
                selectinload(Product.pricing_options),
                selectinload(Product.publisher_selections),
                selectinload(Product.inventory_profile).selectinload(InventoryProfile.publisher_selections),
                selectinload(Product.tenant).selectinload(Tenant.publishers).selectinload(Publisher.format_options),
            )
            .where(Product.tenant_id == self._tenant_id)
            .order_by(Product.product_id)
        )
        if product_ids is not None:
            stmt = stmt.where(Product.product_id.in_(list(product_ids)))
        return list(self._session.scalars(stmt).all())

    def list_by_ids(self, product_ids: list[str]) -> list[Product]:
        """Get products by a list of IDs within the tenant.

        Eagerly loads pricing_options and tenant.
        """
        if not product_ids:
            return []
        stmt = (
            select(Product)
            .options(joinedload(Product.pricing_options), joinedload(Product.tenant))
            .where(
                Product.tenant_id == self._tenant_id,
                Product.product_id.in_(product_ids),
            )
        )
        return list(self._session.execute(stmt).unique().scalars().all())

    def inventory_mappings(self, product_id: str) -> list[tuple[ProductInventoryMapping, GAMInventory | None]]:
        """The product's ProductInventoryMapping rows, each with the synced GAM inventory it names.

        The inventory is ``None`` when no synced ``GAMInventory`` row of the mapping's type and
        id exists for the tenant. Ordered by mapping id.
        """
        stmt = (
            select(ProductInventoryMapping, GAMInventory)
            .outerjoin(
                GAMInventory,
                and_(
                    GAMInventory.tenant_id == ProductInventoryMapping.tenant_id,
                    GAMInventory.inventory_type == ProductInventoryMapping.inventory_type,
                    GAMInventory.inventory_id == ProductInventoryMapping.inventory_id,
                ),
            )
            .where(
                ProductInventoryMapping.tenant_id == self._tenant_id,
                ProductInventoryMapping.product_id == product_id,
            )
            .order_by(ProductInventoryMapping.id)
        )
        return [(mapping, inventory) for mapping, inventory in self._session.execute(stmt).all()]

    def line_item_config(self, product: Product) -> dict[str, Any]:
        """The implementation config a GAM line item for *product* is booked with.

        ``Product.line_item_config`` over the product's own ``inventory_mappings``: the one
        entry point both booking paths (the create gate and the approval replay) resolve
        through, so both read the same inputs.

        A dynamic variant also books its signal's audience criterion, built from the
        tenant's current GAM targeting settings. A variant whose activation key those
        settings cannot map is refused with ``AdCPProductUnavailableError``.
        """
        config = product.line_item_config(self.inventory_mappings(product.product_id))
        if not product.is_dynamic_variant:
            return config

        from src.adapters.signal_targeting import (
            activation_key_can_target,
            merge_activation_key_targeting,
            targeting_settings_from_adapter_config,
        )
        from src.core.database.repositories.adapter_config import AdapterConfigRepository
        from src.core.exceptions import AdCPProductUnavailableError

        adapter_config = AdapterConfigRepository(self._session, self._tenant_id).find_by_tenant()
        targeting_key_ids, axe_include_key = targeting_settings_from_adapter_config(adapter_config)
        activation_key = product.activation_key
        if not activation_key_can_target(activation_key, targeting_key_ids, axe_include_key):
            logger.error(
                f"Dynamic variant {product.product_id} has no usable activation key "
                "with the tenant's GAM targeting settings; refusing booking"
            )
            raise AdCPProductUnavailableError()
        return merge_activation_key_targeting(config, activation_key, targeting_key_ids, axe_include_key)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create(self, product: Product) -> Product:
        """Persist a new product within this tenant.

        The product.tenant_id must match the repository's tenant_id.
        Raises ValueError if there is a tenant mismatch, and
        :class:`~src.core.format_satisfaction.FormatOptionsOutsideCommonIntersection` if the
        product sells several publishers without placements and declares an option not all of
        them accept.

        Does NOT commit — the UoW handles that.
        """
        if product.tenant_id != self._tenant_id:
            raise ValueError(
                f"Tenant mismatch: product.tenant_id={product.tenant_id!r} != repository tenant_id={self._tenant_id!r}"
            )
        # Added before the check, so the pending product reads its tenant's publishers' format
        # catalogs (``Product.format_contract``); a refused product leaves the session again.
        self._session.add(product)
        try:
            refuse_outside_common_intersection(product)
        except FormatOptionsOutsideCommonIntersection:
            self._session.expunge(product)
            raise
        self._session.flush()
        return product

    def update_fields(self, product_id: str, **kwargs: Any) -> Product | None:
        """Update arbitrary fields on a product within this tenant.

        Only updates fields that are valid Product column attributes.
        Returns the updated Product, or None if not found in this tenant.
        Raises ValueError if any kwarg is not a valid Product attribute or
        if the caller attempts to update an immutable field (tenant_id,
        product_id), and for the updated product :meth:`create` refuses.
        """
        blocked = self._IMMUTABLE_FIELDS & kwargs.keys()
        if blocked:
            raise ValueError(f"Cannot update immutable field(s): {', '.join(sorted(blocked))}")
        product = self.get_by_id(product_id)
        if product is None:
            return None
        for key, value in kwargs.items():
            if not hasattr(product, key):
                raise ValueError(f"Product has no attribute {key!r}")
            setattr(product, key, value)
        refuse_outside_common_intersection(product)
        self._session.flush()
        return product
