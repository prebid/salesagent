"""
Google Ad Manager Sync Manager

This manager coordinates synchronization operations between GAM and the database:
- Orchestrates inventory and orders sync operations
- Manages sync scheduling and status tracking
- Provides error recovery and retry logic
- Handles both inventory and orders synchronization
- Integrates with database for persistence

Extracted from sync_api.py and related services to provide centralized
sync orchestration within the modular GAM architecture.
"""

import json
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from src.adapters.gam.client import GAMClientManager
from src.adapters.gam.inventory_discovery import GAMInventoryDiscovery
from src.adapters.gam.managers.inventory import GAMInventoryManager
from src.adapters.gam.managers.orders import GAMOrdersManager
from src.adapters.gam.orders_discovery import GAMOrdersDiscovery
from src.services.sync_jobs import recording_job_failure

logger = logging.getLogger(__name__)

#: Who triggered a recorded job, as (``triggered_by``, ``triggered_by_id``).
type Trigger = tuple[str, str]

#: The trigger the full, inventory and selective syncs record: the sync API is their one caller.
_SYNC_API: Trigger = ("api", "api_sync")


class GAMSyncManager:
    """Manages sync operations between GAM and database with scheduling and error handling."""

    def __init__(
        self,
        client_manager: GAMClientManager,
        inventory_manager: GAMInventoryManager,
        orders_manager: GAMOrdersManager,
        tenant_id: str,
    ):
        """Initialize sync manager.

        Args:
            client_manager: GAM client manager instance
            inventory_manager: GAM inventory manager instance
            orders_manager: GAM orders manager instance
            tenant_id: Tenant identifier
        """
        self.client_manager = client_manager
        self.inventory_manager = inventory_manager
        self.orders_manager = orders_manager
        self.tenant_id = tenant_id

        # Sync configuration
        self.sync_timeout = timedelta(minutes=30)  # Maximum sync time
        self.retry_attempts = 3
        self.retry_delay = timedelta(minutes=5)

        logger.info(f"Initialized GAMSyncManager for tenant {tenant_id}")

    # ``InventorySync`` (src/adapters/base.py): each call returns the id of the job it recorded.
    # A full or an inventory sync fetches no custom targeting values (a page reads a key's values
    # from GAM live), so only the selective sync takes limits.

    def full(self, *, force: bool) -> str:
        return self._sync_full(force=force)["sync_id"]

    def inventory(self, *, force: bool) -> str:
        return self._sync_inventory(force=force)["sync_id"]

    def selective(
        self, *, kinds: Sequence[str], custom_targeting_limit: int, audience_segment_limit: int | None
    ) -> str:
        return self._sync_selective(
            kinds=kinds, custom_targeting_limit=custom_targeting_limit, audience_segment_limit=audience_segment_limit
        )["sync_id"]

    def orders(self, *, triggered_by: str, triggered_by_id: str) -> str:
        return self._sync_orders(trigger=(triggered_by, triggered_by_id))["sync_id"]

    def _sync_inventory(self, *, force: bool) -> dict[str, Any]:
        """Synchronize inventory data from GAM to database, custom targeting values not fetched.

        Args:
            force: Force sync even if recent sync exists

        Returns:
            Sync summary with timing and results
        """
        sync_type = "inventory"
        logger.info(f"Starting inventory sync for tenant {self.tenant_id} (force: {force})")

        # Check for recent sync if not forcing
        if not force:
            recent_sync = self._get_recent_sync(sync_type)
            if recent_sync:
                logger.info(f"Recent inventory sync found: {recent_sync['sync_id']}")
                return recent_sync

        def work() -> dict[str, Any]:
            summary = self.inventory_manager.sync_all_inventory()
            self._save_inventory(self.inventory_manager._get_discovery())
            return summary

        return self._run_job(sync_type, "Inventory", work, _SYNC_API)

    def _sync_orders(self, *, trigger: Trigger) -> dict[str, Any]:
        """GAM's orders and line items, read on this sync's client and stored, as one recorded orders job.

        Args:
            trigger: Who triggered the sync, recorded on its job

        Returns:
            Sync summary with timing and results
        """
        logger.info(f"Starting orders sync for tenant {self.tenant_id}")

        def work() -> dict[str, Any]:
            discovery = GAMOrdersDiscovery(self.client_manager.get_client(), self.tenant_id)
            summary = discovery.sync_all()
            self._save_orders(discovery)
            return summary

        return self._run_job("orders", "Orders", work, trigger)

    def _sync_full(self, *, force: bool) -> dict[str, Any]:
        """Perform full synchronization of both inventory and orders.

        Args:
            force: Force sync even if recent sync exists

        Returns:
            Combined sync summary
        """
        logger.info(f"Starting full sync for tenant {self.tenant_id} (force: {force})")

        # The inventory and orders syncs run as jobs of their own, between this job's units.
        # One that fails has recorded its own job; this job takes over its text.
        def work() -> dict[str, Any]:
            start_time = datetime.now(UTC)
            combined_summary: dict[str, Any] = {
                "tenant_id": self.tenant_id,
                "sync_time": start_time.isoformat(),
            }

            # Sync inventory first
            inventory_result = self._sync_inventory(force=True)
            combined_summary["inventory"] = inventory_result.get("summary", {})

            # Then sync orders
            orders_result = self._sync_orders(trigger=_SYNC_API)
            combined_summary["orders"] = orders_result.get("summary", {})

            # Calculate total duration
            end_time = datetime.now(UTC)
            combined_summary["duration_seconds"] = (end_time - start_time).total_seconds()
            return combined_summary

        return self._run_job("full", "Full", work, _SYNC_API)

    def _sync_selective(
        self, *, kinds: Sequence[str], custom_targeting_limit: int, audience_segment_limit: int | None
    ) -> dict[str, Any]:
        """Perform selective synchronization of specific inventory types.

        Args:
            kinds: Inventory types to sync (ad_units, placements, labels, custom_targeting, audience_segments)
            custom_targeting_limit: Maximum number of values per custom targeting key (default 1000)
            audience_segment_limit: Maximum number of audience segments to sync (None = unlimited)

        Returns:
            Sync summary with timing and results
        """
        logger.info(f"Starting selective sync for tenant {self.tenant_id}: {list(kinds)}")

        def work() -> dict[str, Any]:
            # Get discovery instance
            discovery = self.inventory_manager._get_discovery()

            # Perform selective sync using the discovery's sync_selective method
            summary = discovery.sync_selective(
                sync_types=list(kinds),
                custom_targeting_limit=custom_targeting_limit,
                audience_segment_limit=audience_segment_limit,
            )
            self._save_inventory(discovery)
            return summary

        return self._run_job("selective", "Selective", work, _SYNC_API)

    def _run_job(
        self, sync_type: str, label: str, work: Callable[[], dict[str, Any]], trigger: Trigger
    ) -> dict[str, Any]:
        """Run *work* as a new job of *sync_type* that *trigger* asked for, and record its summary, or its failure, on the job.

        Each step is a unit of work of its own, and none is open while *work* runs: every
        unit shares the thread's scoped session, so one opened inside another (a nested
        sync's, under a full sync) would close the outer one's session. The job is committed
        before it runs, so a failure always has a row to land on, and committed running
        before the work starts, so another caller sees it in progress.
        """
        # Imported here: the repositories package imports the adapters (repositories.account
        # -> core.helpers), and so this module, while it is still importing.
        from src.core.database.repositories.uow import SyncJobUoW

        sync_id = self._create_sync_job(sync_type, trigger)

        with recording_job_failure(self.tenant_id, sync_id, f"{label} sync failed for tenant {self.tenant_id}"):
            with SyncJobUoW(self.tenant_id) as uow:
                assert uow.sync_jobs is not None
                uow.sync_jobs.mark_running(sync_id)

            summary = work()

            with SyncJobUoW(self.tenant_id) as uow:
                assert uow.sync_jobs is not None
                uow.sync_jobs.mark_completed(sync_id, summary)

        logger.info(f"{label} sync completed for tenant {self.tenant_id}: {summary}")
        return {
            "sync_id": sync_id,
            "status": "completed",
            "summary": summary,
        }

    def _save_inventory(self, discovery: GAMInventoryDiscovery) -> None:
        """Write what *discovery* found to the database, in a unit of work of its own that closes before the job's next unit."""
        from src.core.database.repositories.uow import GAMInventoryUoW

        with GAMInventoryUoW(self.tenant_id) as uow:
            assert uow.inventory is not None
            uow.inventory.save_discovery(discovery)

    def _save_orders(self, discovery: GAMOrdersDiscovery) -> None:
        """Write the orders and line items *discovery* read, in a unit of work of its own that closes before the job's next unit."""
        from src.core.database.repositories.uow import GAMOrdersUoW

        synced_at = datetime.now(UTC)
        with GAMOrdersUoW(self.tenant_id) as uow:
            assert uow.orders is not None and uow.line_items is not None
            uow.orders.save_synced((order.row() for order in discovery.orders.values()), synced_at)
            uow.line_items.save_synced((line_item.row() for line_item in discovery.line_items.values()), synced_at)
        logger.info(f"Saved {len(discovery.orders)} orders and {len(discovery.line_items)} line items to database")

    def _get_recent_sync(self, sync_type: str) -> dict[str, Any] | None:
        """Get recent sync if it exists (today).

        Args:
            sync_type: Type of sync to check

        Returns:
            Recent sync info or None
        """
        from src.core.database.repositories.uow import SyncJobUoW

        today = datetime.now(UTC).replace(hour=0, minute=0, second=0)

        with SyncJobUoW(self.tenant_id) as uow:
            assert uow.sync_jobs is not None
            recent_sync = uow.sync_jobs.find_recent(sync_type, today)

            if not recent_sync:
                return None

            if recent_sync.status == "running":
                return {
                    "sync_id": recent_sync.sync_id,
                    "status": "running",
                    "message": "Sync already in progress",
                }
            else:
                summary = json.loads(recent_sync.summary) if recent_sync.summary else {}
                return {
                    "sync_id": recent_sync.sync_id,
                    "status": "completed",
                    "completed_at": recent_sync.completed_at.isoformat() if recent_sync.completed_at else None,
                    "summary": summary,
                    "message": "Recent sync exists",
                }

    def _create_sync_job(self, sync_type: str, trigger: Trigger) -> str:
        """Create a new sync job record, pending, in a unit of work of its own.

        Args:
            sync_type: Type of sync (inventory, orders, full)
            trigger: Who/what triggered the sync

        Returns:
            The created job's sync id
        """
        # Imported here: gam.Adapter imports this package.
        from src.adapters import gam
        from src.core.database.repositories.uow import SyncJobUoW

        sync_id = f"sync_{self.tenant_id}_{sync_type}_{int(datetime.now(UTC).timestamp())}"
        triggered_by, triggered_by_id = trigger

        with SyncJobUoW(self.tenant_id) as uow:
            assert uow.sync_jobs is not None
            uow.sync_jobs.create(
                sync_id,
                sync_type,
                adapter_type=gam.ID,
                status="pending",
                triggered_by=triggered_by,
                triggered_by_id=triggered_by_id,
            )

        logger.info(f"Created sync job {sync_id} for tenant {self.tenant_id}")
        return sync_id
