"""Product repository — tenant-scoped data access for products.

Core invariant: every query includes tenant_id in the WHERE clause. The tenant_id
is set at construction time and injected into all queries automatically.

"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from src.core.adapter_product import ProductAuthoringInputs, ProductConnectionInputs, product_config_for
from src.core.database.models import (
    AdapterConfig,
    InventoryProfile,
    Product,
    ProductConnection,
    ProductVersion,
    Publisher,
    Tenant,
)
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

    _IMMUTABLE_FIELDS: frozenset[str] = frozenset(
        {"tenant_id", "product_id", "connection_memberships", "published_version", "published_version_id"}
    )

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
        stmt = select(Product).where(
            Product.tenant_id == self._tenant_id,
            Product.is_dynamic.is_(True),
            Product.archived_at.is_(None),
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

    def lock_for_acceptance(self, product_ids: Collection[str]) -> dict[str, int]:
        """Serialize this catalog read with every publisher in a fixed product order."""
        rows = self._session.execute(
            select(Product.product_id, Product.published_version_id)
            .where(Product.tenant_id == self._tenant_id, Product.product_id.in_(product_ids))
            .order_by(Product.product_id)
            .with_for_update(read=True)
        )
        return {product_id: version_id for product_id, version_id in rows if version_id is not None}

    def versions_by_id(self, version_ids: Collection[int]) -> list[ProductVersion]:
        return list(
            self._session.scalars(
                select(ProductVersion).where(
                    ProductVersion.tenant_id == self._tenant_id, ProductVersion.version_id.in_(version_ids)
                )
            )
        )

    def connection_inputs(self, product_ids: Collection[str]) -> dict[str, ProductConnectionInputs]:
        """Read the configured owners and their persisted product documents.

        Existing unbound products have an empty tuple; missing/foreign products are
        absent. No caller can mistake either for an implicit tenant connection.
        """
        return self.connection_inputs_for(self.list_by_ids(list(product_ids)))

    def connection_inputs_for(self, products: Collection[Product]) -> dict[str, ProductConnectionInputs]:
        """Resolve ownership and adapter inputs for products already read on this transaction."""
        documents: dict[str, dict[str, dict[str, Any]]] = {
            product.product_id: {} for product in products if product.tenant_id == self._tenant_id
        }
        reviews: dict[str, set[str]] = {product_id: set() for product_id in documents}
        for row in self._session.scalars(
            select(ProductConnection)
            .where(
                ProductConnection.tenant_id == self._tenant_id,
                ProductConnection.product_id.in_(documents),
            )
            .order_by(ProductConnection.connection_id)
        ):
            documents[row.product_id][row.connection_id] = deepcopy(row.config_document)
            if row.requires_review:
                reviews[row.product_id].add(row.connection_id)
        return {key: ProductConnectionInputs(value, frozenset(reviews[key])) for key, value in documents.items()}

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def _preflight_connections(self, connection_ids: Collection[str]) -> tuple[str, ...]:
        identifiers = tuple(dict.fromkeys(connection_ids))
        if identifiers:
            found = set(
                self._session.scalars(
                    select(AdapterConfig.connection_id).where(
                        AdapterConfig.tenant_id == self._tenant_id,
                        AdapterConfig.connection_id.in_(identifiers),
                    )
                ).all()
            )
            if found != set(identifiers):
                raise ValueError("connection is unavailable in this tenant")
        return identifiers

    def _attach_connections(self, product: Product, connection_ids: Collection[str]) -> None:
        existing = {membership.connection_id for membership in product.connection_memberships}
        for connection_id in connection_ids:
            if connection_id not in existing:
                self._store_catalog_connection(product, connection_id)

    def _store_catalog_connection(self, product: Product, connection_id: str) -> None:
        self.set_connection_config(
            product,
            connection_id,
            product.implementation_config or {},
            inherited=product.effective_implementation_config if product.inventory_profile_id is not None else None,
        )

    def set_connection_config(
        self, product: Product, connection_id: str, values: dict[str, Any], *, inherited: dict[str, Any] | None = None
    ) -> None:
        """Write the selected owner's validated product document, including its initial binding."""
        if product.tenant_id != self._tenant_id:
            raise ValueError("product is unavailable in this tenant")
        from src.core.database.repositories.connection import ConnectionRepository

        owner = ConnectionRepository(self._session, self._tenant_id).get_row(connection_id)
        document = deepcopy(values)
        requires_review = not document.pop("auto_create_enabled", True)
        from src.adapters.catalog import product_inventory
        from src.core.helpers import enum_value

        validated = product_config_for(
            owner.adapter_type,
            document,
            inherited=inherited,
            authoring=ProductAuthoringInputs(
                enum_value(product.delivery_type),
                product.format_ids,
                product.format_options,
                product_inventory(self._session, product, owner),
            ),
        )
        document = validated.model_dump(mode="json", by_alias=True)
        requires_review = requires_review or validated.requires_booking_review
        membership = next((row for row in product.connection_memberships if row.connection_id == connection_id), None)
        if membership is None:
            product.connection_memberships.append(
                ProductConnection(
                    tenant_id=self._tenant_id,
                    product_id=product.product_id,
                    connection_id=connection_id,
                    config_document=document,
                    requires_review=requires_review,
                )
            )
        else:
            membership.config_document = document
            membership.requires_review = requires_review
        self._session.flush()

    def sync_product_config(self, product: Product) -> None:
        """Materialize catalog/profile edits for the connection the product form is editing."""
        memberships = product.connection_memberships
        if len(memberships) > 1:
            raise ValueError("Select a connection to edit a product with several configured owners")
        if memberships:
            connection_id = memberships[0].connection_id
        else:
            connection = product.tenant.adapter_config
            if connection is None:
                return
            connection_id = connection.connection_id
        self._store_catalog_connection(product, connection_id)

    def sync_profile_products(self, profile_id: int) -> None:
        for product in self._session.scalars(
            select(Product).where(Product.tenant_id == self._tenant_id, Product.inventory_profile_id == profile_id)
        ):
            self.sync_product_config(product)

    def add_connection(self, product_id: str, connection_id: str) -> None:
        """Attach exactly the named owner after scoped preflight, without replacing another."""
        product = self.get_by_id(product_id)
        if product is None:
            raise ValueError("product is unavailable in this tenant")
        identifiers = self._preflight_connections((connection_id,))
        self._attach_connections(product, identifiers)
        self._session.flush()

    def create(self, product: Product, *, connection_ids: Collection[str] | None = None) -> Product:
        """Persist a new product within this tenant.

        The product.tenant_id must match the repository's tenant_id.
        Raises ValueError if there is a tenant mismatch, and
        :class:`~src.core.format_satisfaction.FormatOptionsOutsideCommonIntersection` if the
        product sells several publishers without placements and declares an option not all of
        them accept.

        Initial memberships must be supplied through connection_ids, not a prepopulated relationship.
        Does NOT commit — the UoW handles that.
        """
        if product.tenant_id != self._tenant_id:
            raise ValueError(
                f"Tenant mismatch: product.tenant_id={product.tenant_id!r} != repository tenant_id={self._tenant_id!r}"
            )
        if product.connection_memberships:
            raise ValueError("Initial connection memberships must be supplied through connection_ids")
        if connection_ids is None:
            configured = self._session.scalars(
                select(AdapterConfig.connection_id).where(AdapterConfig.tenant_id == self._tenant_id)
            ).all()
            connection_ids = configured if len(configured) == 1 else ()
        identifiers = self._preflight_connections(connection_ids)
        # Added before the check, so the pending product reads its tenant's publishers' format
        # catalogs (``Product.format_contract``); a refused product leaves the session again.
        self._session.add(product)
        try:
            refuse_outside_common_intersection(product)
        except FormatOptionsOutsideCommonIntersection:
            self._session.expunge(product)
            raise
        self._attach_connections(product, identifiers)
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
        if {"implementation_config", "inventory_profile_id"} & kwargs.keys():
            self.sync_product_config(product)
        self._session.flush()
        return product
