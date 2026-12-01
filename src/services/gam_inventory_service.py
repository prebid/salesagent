"""
Service layer for GAM inventory management.

This service:
- Syncs inventory from GAM to database
- Provides inventory browsing and search
- Manages product-inventory mappings
- Handles inventory updates and caching
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import Engine, String, and_, delete, func, or_, select
from sqlalchemy.orm import Session, scoped_session, sessionmaker

from src.adapters.gam_inventory_discovery import (
    AdUnit,
    AudienceSegment,
    CustomTargetingKey,
    CustomTargetingValue,
    GAMInventoryDiscovery,
    Label,
    Placement,
)
from src.core.database.database_session import get_engine
from src.core.database.models import GAMInventory, Product, ProductInventoryMapping
from src.core.database.repositories.gam_inventory import GAMInventoryRepository
from src.services.gam_product_config_service import product_gam_slots


class _ProcessEngineSession(Session):
    """A session on the process's one engine (``get_engine``), looked up when it connects, not at import."""

    def get_bind(self, *args: Any, **kwargs: Any) -> Engine:
        return get_engine()


#: Thread-local sessions for the sync API, separate from ``get_db_session``'s, on the same
#: engine: a sync's failure is recorded in a unit of work of its own while this session
#: still holds the failed work.
db_session: scoped_session[Session] = scoped_session(sessionmaker(class_=_ProcessEngineSession))

logger = logging.getLogger(__name__)

#: How many rows the sync writes in one transaction: memory and each commit stay bounded.
BATCH_SIZE = 500

#: One thing discovery reads from GAM that the sync writes a row for. A targeting value comes
#: with its key, which names its path and half of its metadata.
SyncedItem = (
    AdUnit | Placement | Label | CustomTargetingKey | AudienceSegment | tuple[CustomTargetingKey, CustomTargetingValue]
)


def _synced_row(item: SyncedItem, sync_time: datetime) -> GAMInventory:
    """The ``gam_inventory`` row of one item discovery read from GAM.

    The kind of row follows from the item's own class, so no caller names a kind beside an
    item of another one, and the row itself is :meth:`GAMInventoryRepository.build_row`'s.
    """
    build = partial(GAMInventoryRepository.build_row, last_synced=sync_time)
    match item:
        case AdUnit():
            return build(
                inventory_type="ad_unit",
                inventory_id=item.id,
                name=item.name,
                path=item.path,
                status=item.status.value,
                inventory_metadata={
                    "ad_unit_code": item.ad_unit_code,
                    "parent_id": item.parent_id,
                    "description": item.description,
                    "target_window": item.target_window,
                    "explicitly_targeted": item.explicitly_targeted,
                    "has_children": item.has_children,
                    "sizes": item.sizes,
                    "effective_applied_labels": item.effective_applied_labels,
                },
            )
        case Placement():
            return build(
                inventory_type="placement",
                inventory_id=item.id,
                name=item.name,
                path=[item.name],  # Placements don't have hierarchy
                status=item.status,
                inventory_metadata={
                    "placement_code": item.placement_code,
                    "description": item.description,
                    "is_ad_sense_targeting_enabled": item.is_ad_sense_targeting_enabled,
                    "ad_unit_ids": item.ad_unit_ids,
                    "targeting_description": item.targeting_description,
                },
            )
        case Label():
            return build(
                inventory_type="label",
                inventory_id=item.id,
                name=item.name,
                path=[item.name],
                status="ACTIVE" if item.is_active else "INACTIVE",
                inventory_metadata={
                    "description": item.description,
                    "ad_category": item.ad_category,
                    "label_type": item.label_type,
                },
            )
        case CustomTargetingKey():
            return build(
                inventory_type="custom_targeting_key",
                inventory_id=item.id,
                name=item.name,
                path=[item.display_name],
                status=item.status,
                inventory_metadata={
                    "display_name": item.display_name,
                    "type": item.type,  # PREDEFINED or FREEFORM
                    "reportable_type": item.reportable_type,
                },
            )
        case AudienceSegment():
            return build(
                inventory_type="audience_segment",
                inventory_id=item.id,
                name=item.name,
                path=[item.type, item.name],  # e.g. ["FIRST_PARTY", "Sports Enthusiasts"]
                status=item.status,
                inventory_metadata={
                    "description": item.description,
                    "category_ids": item.category_ids,
                    "type": item.type,  # FIRST_PARTY or THIRD_PARTY
                    "size": item.size,
                    "data_provider_name": item.data_provider_name,
                    "segment_type": item.segment_type,  # RULE_BASED, SHARED, etc.
                },
            )
        case (key, value):
            return build(
                inventory_type="custom_targeting_value",
                inventory_id=value.id,
                name=value.name,
                path=[key.display_name, value.display_name],
                status=value.status,
                inventory_metadata={
                    "custom_targeting_key_id": value.custom_targeting_key_id,
                    "display_name": value.display_name,
                    "match_type": value.match_type,
                    "key_name": key.name,
                    "key_display_name": key.display_name,
                },
            )


class GAMInventoryService:
    """Service for managing GAM inventory data."""

    def __init__(self, db_session: Session):
        self.db = db_session

    def _save_inventory_to_db(self, tenant_id: str, discovery: GAMInventoryDiscovery) -> None:
        """Write everything *discovery* holds, then mark what it did not return as stale.

        The full sync: a row per ad unit, placement, label, targeting key, targeting value and
        audience segment, each kind through :meth:`_write_inventory_batch`, so no more than one
        batch of rows is built at a time and each batch is its own transaction.
        """
        sync_time = datetime.now(UTC)
        keys = discovery.custom_targeting_keys
        if not discovery.placements:
            logger.warning(
                "No placements found in discovery object for tenant %s. This could indicate: (1) no placements "
                "exist in GAM, (2) placement discovery failed, or (3) all placements are ARCHIVED",
                tenant_id,
            )

        self._write_inventory_batch(tenant_id, list(discovery.ad_units.values()), sync_time)
        self._write_inventory_batch(tenant_id, list(discovery.placements.values()), sync_time)
        self._write_inventory_batch(tenant_id, list(discovery.labels.values()), sync_time)
        self._write_inventory_batch(tenant_id, list(keys.values()), sync_time)
        self._write_inventory_batch(
            tenant_id,
            [(key, value) for key in keys.values() for value in discovery.custom_targeting_values.get(key.id, [])],
            sync_time,
        )
        self._write_inventory_batch(tenant_id, list(discovery.audience_segments.values()), sync_time)
        self._mark_stale_inventory(tenant_id, sync_time)

    def _write_inventory_batch(self, tenant_id: str, items: Sequence[SyncedItem], sync_time: datetime) -> None:
        """Write a row per item, ``BATCH_SIZE`` rows to a transaction.

        The one writer of synced items, for the full sync and the background one: each batch
        goes through :meth:`_flush_batch`, which commits it under a timeout, so memory and a
        single commit stay bounded however large the inventory is.

        Args:
            tenant_id: Tenant ID
            items: What discovery read from GAM; a targeting value comes with its key
            sync_time: Sync timestamp
        """
        for start in range(0, len(items), BATCH_SIZE):
            self._flush_batch(tenant_id, [_synced_row(item, sync_time) for item in items[start : start + BATCH_SIZE]])
        if items:
            logger.info("Wrote %s inventory items in batches of %s", len(items), BATCH_SIZE)

    def _update_adapter_config_targeting_keys(self, tenant_id: str):
        """Update adapter_config.custom_targeting_keys from gam_inventory table.

        This ensures GAMTargetingManager.resolve_custom_targeting_key_id()
        can find the key name → GAM ID mapping needed for Media Buy approval.

        Args:
            tenant_id: Tenant ID to update
        """
        try:
            # Build mapping from gam_inventory table
            key_mapping = GAMInventoryRepository(self.db, tenant_id).inventory_ids_by_name("custom_targeting_key")

            if key_mapping:
                # Update adapter_config via repository
                from src.core.database.repositories.adapter_config import AdapterConfigRepository

                adapter_repo = AdapterConfigRepository(self.db, tenant_id)
                adapter_repo.update_custom_targeting_keys(key_mapping)
                self.db.commit()
                logger.info(
                    f"Updated adapter_config.custom_targeting_keys with {len(key_mapping)} keys for tenant {tenant_id}"
                )
            else:
                logger.info(f"No custom targeting keys found in gam_inventory for tenant {tenant_id}")
        except Exception as e:
            logger.error(f"Failed to update adapter_config.custom_targeting_keys: {e}", exc_info=True)

    def _flush_batch(self, tenant_id: str, rows: Sequence[GAMInventory]) -> None:
        """Write a batch of rows and commit it, with timeout and connection recovery.

        Args:
            tenant_id: Tenant ID
            rows: The batch; each row inserts a new item or updates a held one in place
        """
        from sqlalchemy.exc import DBAPIError, OperationalError

        from src.adapters.gam.utils.timeout_handler import timeout
        from src.core.exceptions import AdCPServiceUnavailableError

        @timeout(seconds=120)  # 2 minute timeout for database operations
        def _commit_with_timeout():
            """Commit with timeout to prevent indefinite hangs."""
            self.db.commit()

        try:
            if rows:
                logger.info("📝 Starting upsert of %s items...", len(rows))
                GAMInventoryRepository(self.db, tenant_id).upsert(rows)
                logger.info("✅ Batch wrote %s items", len(rows))
            logger.info("💾 Committing batch transaction (120s timeout)...")
            _commit_with_timeout()
            logger.info("✅ Batch committed successfully")
        except AdCPServiceUnavailableError as e:
            logger.error(f"⏰ Database commit timed out after 120s: {e}")
            logger.error("   Item count: %s", len(rows))
            logger.error("   This usually indicates: lost connection, lock contention, or large transaction")
            self.db.rollback()
            # A DB commit timeout is SERVICE_UNAVAILABLE, per AdCP.1
            # transport-errors.mdx Rule 1, which names this exact translation.
            raise AdCPServiceUnavailableError(internal_detail=e) from e
        except (OperationalError, DBAPIError) as e:
            # Connection errors - log and re-raise with context
            logger.error(f"❌ Database connection error during batch write: {e}")
            logger.error("   Item count: %s", len(rows))
            logger.error("   Connection may have been lost during long-running sync")
            self.db.rollback()
            # Re-raise the original error with additional context
            raise OperationalError(
                "Database connection lost during batch write. This can happen in long-running syncs if the connection times out.",
                params=None,
                orig=e.orig if hasattr(e, "orig") and e.orig is not None else Exception("Unknown error"),
            ) from e
        except Exception as e:
            logger.error(f"❌ Batch write failed: {e}", exc_info=True)
            logger.error("   Item count: %s", len(rows))
            self.db.rollback()
            raise

    def _mark_stale_inventory(self, tenant_id: str, sync_time: datetime) -> None:
        """Mark inventory items not updated in this sync as stale.

        Args:
            tenant_id: Tenant ID
            sync_time: Current sync timestamp
        """
        GAMInventoryRepository(self.db, tenant_id).mark_stale(sync_time - timedelta(seconds=1))
        self.db.commit()
        logger.info("Marked stale inventory items")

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
