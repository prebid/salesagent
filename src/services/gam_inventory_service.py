"""
Service layer for GAM inventory management.

This service:
- Syncs inventory from GAM to database
- Provides inventory browsing and search
- Manages product-inventory mappings
- Handles inventory updates and caching
"""

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, String, and_, delete, func, or_, select
from sqlalchemy.orm import Session, scoped_session, sessionmaker

from src.core.database.database_session import get_engine
from src.core.database.models import GAMInventory, Product, ProductInventoryMapping
from src.services.gam_product_config_service import product_gam_slots


class _ProcessEngineSession(Session):
    """A session on the process's one engine (``get_engine``), looked up when it connects, not at import."""

    def get_bind(self, *args: Any, **kwargs: Any) -> Engine:
        return get_engine()


#: Thread-local sessions for the sync API, separate from ``get_db_session``'s, on the same
#: engine: a sync route holds this one open while the sync's units of work open and close
#: ``get_db_session``'s, and a unit's exit closes only the session it opened.
db_session: scoped_session[Session] = scoped_session(sessionmaker(class_=_ProcessEngineSession))

logger = logging.getLogger(__name__)


class GAMInventoryService:
    """Service for managing GAM inventory data."""

    def __init__(self, db_session: Session):
        self.db = db_session

    def search_inventory(
        self,
        tenant_id: str,
        query: str | None = None,
        inventory_type: str | None = None,
        status: str | None = None,
        sizes: list[dict[str, int]] | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """
        Search inventory with filters.

        For large inventories, results are limited to prevent timeouts.
        Use more specific search terms to narrow results.

        Args:
            tenant_id: Tenant ID
            query: Text search in name/path
            inventory_type: Filter by type (ad_unit, placement, label)
            status: Filter by status
            sizes: Filter ad units by size support
            limit: Maximum results to return (default 500)

        Returns:
            List of matching inventory items (up to limit)
        """
        filters = [GAMInventory.tenant_id == tenant_id, GAMInventory.status != "STALE"]

        if inventory_type:
            filters.append(GAMInventory.inventory_type == inventory_type)

        if status:
            filters.append(GAMInventory.status == status)

        if query:
            # Search in name and path
            filters.append(
                or_(GAMInventory.name.ilike(f"%{query}%"), func.cast(GAMInventory.path, String).ilike(f"%{query}%"))
            )

        stmt = select(GAMInventory).where(and_(*filters)).order_by(GAMInventory.name).limit(limit)
        results = self.db.scalars(stmt).all()

        # Filter by sizes if specified
        if sizes and inventory_type in (None, "ad_unit"):
            filtered_results = []
            for result in results:
                if result.inventory_type != "ad_unit":
                    if inventory_type is None:
                        continue
                    filtered_results.append(result)
                    continue

                unit_sizes = result.inventory_metadata.get("sizes", []) if result.inventory_metadata else []
                has_matching_size = False

                for required_size in sizes:
                    for unit_size in unit_sizes:
                        if (
                            unit_size["width"] == required_size["width"]
                            and unit_size["height"] == required_size["height"]
                        ):
                            has_matching_size = True
                            break
                    if has_matching_size:
                        break

                if has_matching_size:
                    filtered_results.append(result)

            results = filtered_results

        # Convert to dict format
        return [
            {
                "id": item.inventory_id,
                "type": item.inventory_type,
                "name": item.name,
                "path": item.path,
                "status": item.status,
                "metadata": item.inventory_metadata,
                # item.last_synced is a datetime object from the database, not DateTime column
                "last_synced": (item.last_synced.isoformat() if isinstance(item.last_synced, datetime) else None),
            }
            for item in results
        ]

    def get_product_inventory(self, tenant_id: str, product_id: str) -> dict[str, Any] | None:
        """
        Get inventory mappings for a product.

        Args:
            tenant_id: Tenant ID
            product_id: Product ID

        Returns:
            Product inventory configuration or None if product not found
        """
        # Get product
        product_stmt = select(Product).where(and_(Product.tenant_id == tenant_id, Product.product_id == product_id))
        product = self.db.scalars(product_stmt).first()

        if not product:
            return None

        # Get mappings
        mappings_stmt = select(ProductInventoryMapping).where(
            and_(ProductInventoryMapping.tenant_id == tenant_id, ProductInventoryMapping.product_id == product_id)
        )
        mappings = self.db.scalars(mappings_stmt).all()

        # Get inventory details
        ad_units = []
        placements = []

        for mapping in mappings:
            inventory_stmt = select(GAMInventory).where(
                and_(
                    GAMInventory.tenant_id == tenant_id,
                    GAMInventory.inventory_type == mapping.inventory_type,
                    GAMInventory.inventory_id == mapping.inventory_id,
                )
            )
            inventory = self.db.scalars(inventory_stmt).first()

            if inventory:
                item = {
                    "id": inventory.inventory_id,
                    "name": inventory.name,
                    "path": inventory.path,
                    "is_primary": mapping.is_primary,
                    "metadata": inventory.inventory_metadata,
                }

                if mapping.inventory_type == "ad_unit":
                    ad_units.append(item)
                elif mapping.inventory_type == "placement":
                    placements.append(item)

        return {
            "product_id": product_id,
            "product_name": product.name,
            "ad_units": ad_units,
            "placements": placements,
            "total_mappings": len(mappings),
        }

    def update_product_inventory(
        self,
        tenant_id: str,
        product_id: str,
        ad_unit_ids: list[str],
        placement_ids: list[str] | None = None,
        primary_ad_unit_id: str | None = None,
    ) -> bool:
        """
        Update product inventory mappings.

        Args:
            tenant_id: Tenant ID
            product_id: Product ID
            ad_unit_ids: List of ad unit IDs to map
            placement_ids: Optional list of placement IDs
            primary_ad_unit_id: Optional primary ad unit

        Returns:
            Success boolean
        """
        try:
            # Verify product exists
            product_stmt = select(Product).where(and_(Product.tenant_id == tenant_id, Product.product_id == product_id))
            product = self.db.scalars(product_stmt).first()

            if not product:
                return False

            # Delete existing mappings
            delete_stmt = delete(ProductInventoryMapping).where(
                and_(ProductInventoryMapping.tenant_id == tenant_id, ProductInventoryMapping.product_id == product_id)
            )
            self.db.execute(delete_stmt)

            # Add new ad unit mappings
            for ad_unit_id in ad_unit_ids:
                mapping = ProductInventoryMapping(
                    tenant_id=tenant_id,
                    product_id=product_id,
                    inventory_type="ad_unit",
                    inventory_id=ad_unit_id,
                    is_primary=(ad_unit_id == primary_ad_unit_id),
                )
                self.db.add(mapping)

            # Add placement mappings if provided
            if placement_ids:
                for placement_id in placement_ids:
                    mapping = ProductInventoryMapping(
                        tenant_id=tenant_id,
                        product_id=product_id,
                        inventory_type="placement",
                        inventory_id=placement_id,
                        is_primary=False,
                    )
                    self.db.add(mapping)

            # Update product implementation config
            if not product.implementation_config:
                product.implementation_config = {}

            product.implementation_config["targeted_ad_unit_ids"] = ad_unit_ids
            if placement_ids:
                product.implementation_config["targeted_placement_ids"] = placement_ids

            self.db.commit()
            return True

        except Exception as e:
            logger.error(f"Failed to update product inventory: {e}")
            self.db.rollback()
            return False

    def suggest_inventory_for_product(self, tenant_id: str, product_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """
        Suggest inventory based on product configuration.

        Args:
            tenant_id: Tenant ID
            product_id: Product ID
            limit: Maximum suggestions to return

        Returns:
            List of suggested inventory items with scores
        """
        # Get product
        product_stmt = select(Product).where(and_(Product.tenant_id == tenant_id, Product.product_id == product_id))
        product = self.db.scalars(product_stmt).first()

        if not product:
            return []

        # The slots this product's format declarations state, asked of the ONE reader that
        # answers that question for GAM -- the same one that seeds a product's
        # implementation_config and that the order manager reads a package's snapshot with.
        # The size match below scores an ad unit against them.
        #
        # Read off ``Product.format_contract``, not the product's own columns: a product
        # linked to an inventory profile is served and graded against the PROFILE's
        # declarations, so sizing it from its own arms scored ad units against a contract no
        # buyer was ever offered.
        #
        # THE LOOP THIS REPLACES WAS DEAD, not merely legacy-only. It tested
        # ``isinstance(format_id, str)`` while ``models.py:402`` types the column
        # ``Mapped[list[dict[str, str]] | None]`` and every writer stores FormatId DOCUMENTS,
        # so the body never ran and ``creative_sizes`` was ALWAYS empty -- every ad unit was
        # scored with no size signal at all. That is the same defect shape as the GAM seeder's
        # deleted dimension map, which read a ``format_id`` key the stored entries do not
        # carry (salesagent-ne2t3, salesagent-ki6a4).
        contract = product.format_contract
        creative_sizes: list[dict[str, int]] = [
            {"width": slot["width"], "height": slot["height"]}
            for slot in product_gam_slots(contract.format_ids, contract.format_options)
        ]

        # Get keywords from product name and description
        keywords: list[str] = []
        if product.name:
            keywords.extend(product.name.lower().split())
        if product.description:
            keywords.extend(product.description.lower().split()[:5])  # First 5 words

        # Search for matching ad units
        suggestions: list[dict[str, Any]] = []

        # Get active ad units
        ad_units_stmt = select(GAMInventory).where(
            and_(
                GAMInventory.tenant_id == tenant_id,
                GAMInventory.inventory_type == "ad_unit",
                GAMInventory.status == "ACTIVE",
            )
        )
        ad_units = self.db.scalars(ad_units_stmt).all()

        for unit in ad_units:
            score = 0
            reasons: list[str] = []

            # Check size match
            unit_metadata = unit.inventory_metadata if unit.inventory_metadata else {}
            unit_sizes = unit_metadata.get("sizes", [])
            for creative_size in creative_sizes:
                for unit_size in unit_sizes:
                    if unit_size["width"] == creative_size["width"] and unit_size["height"] == creative_size["height"]:
                        score += 10
                        reasons.append(f"Size match: {unit_size['width']}x{unit_size['height']}")

            # Check keyword match
            unit_path_strs = [str(p).lower() for p in unit.path] if unit.path else []
            unit_text = " ".join([unit.name.lower()] + unit_path_strs)
            for keyword in keywords:
                if keyword in unit_text:
                    score += 5
                    reasons.append(f"Keyword match: {keyword}")

            # Prefer explicitly targeted units
            if unit_metadata.get("explicitly_targeted"):
                score += 3
                reasons.append("Explicitly targeted")

            # Prefer specific placements
            if unit.path and len(unit.path) > 2:
                score += 2
                reasons.append("Specific placement")

            if score > 0:
                path_str = " > ".join([str(p) for p in unit.path]) if unit.path else ""
                suggestions.append(
                    {
                        "inventory": {
                            "id": unit.inventory_id,
                            "name": unit.name,
                            "path": path_str,
                            "sizes": unit_sizes,
                        },
                        "score": score,
                        "reasons": reasons,
                    }
                )

        # Sort by score and limit
        suggestions.sort(key=lambda x: int(x["score"]), reverse=True)
        return suggestions[:limit]
