"""Google Ad Manager's inventory manager: the inventory sync's read of the network.

GAM's sync manager (``managers/sync.py``) runs the sync through it, and reads the discovery it holds
to store what was found.
"""

from __future__ import annotations

import logging
from typing import Any

from src.adapters.gam.client import GAMClientManager
from src.adapters.gam.inventory_discovery import GAMInventoryDiscovery

logger = logging.getLogger(__name__)


class GAMInventoryManager:
    """Reads GAM's inventory for the inventory sync, through one discovery built on first use."""

    def __init__(self, client_manager: GAMClientManager, tenant_id: str):
        """Initialize inventory manager.

        Args:
            client_manager: GAM client manager instance
            tenant_id: Tenant identifier
        """
        self.client_manager = client_manager
        self.tenant_id = tenant_id
        self._discovery: GAMInventoryDiscovery | None = None

        logger.info(f"Initialized GAMInventoryManager for tenant {tenant_id}")

    def _get_discovery(self) -> GAMInventoryDiscovery:
        """Get or create GAM inventory discovery instance."""
        if not self._discovery:
            client = self.client_manager.get_client()
            self._discovery = GAMInventoryDiscovery(client, self.tenant_id)
        return self._discovery

    def sync_all_inventory(self) -> dict[str, Any]:
        """Perform full inventory sync from GAM: custom targeting keys, with their values loaded on demand.

        Returns:
            Summary of synced data
        """
        logger.info(f"Starting full inventory sync for tenant {self.tenant_id}")
        return self._get_discovery().sync_all()
