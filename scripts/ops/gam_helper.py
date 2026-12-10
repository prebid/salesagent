"""Helper functions for one Google Ad Manager connection of a tenant."""

import logging

from googleads import ad_manager

from src.core.database.database_session import get_db_session
from src.core.database.repositories.ad_server_connection import ConnectionRepository

logger = logging.getLogger(__name__)


def get_ad_manager_client_for_connection(tenant_id: str, connection_id: str) -> ad_manager.AdManagerClient:
    """A Google Ad Manager client for the tenant's connection *connection_id*.

    Built by ``GAMClientManager.for_adapter_config``, the one way to build a client from the
    connection's OAuth refresh token or service account. Token problems surface at the first
    API call.

    Raises:
        GAMNotConnected: If the connection has no GAM network code or no credentials.
    """
    from src.adapters.gam.client import GAMClientManager

    with get_db_session() as db_session:
        connection = ConnectionRepository(db_session, tenant_id).require_gam(connection_id)
        return GAMClientManager.for_adapter_config(connection).get_client()


def get_gam_network_info(tenant_id: str, connection_id: str) -> dict:
    """
    Get GAM network information for a tenant's connection including timezone and currency.

    Returns:
        Dictionary with network information including timezone, currency, etc.
    """
    try:
        client = get_ad_manager_client_for_connection(tenant_id, connection_id)
        network_service = client.GetService("NetworkService")
        network = network_service.getCurrentNetwork()

        # Extract network information
        network_info = {
            "network_code": network.networkCode,
            "network_id": network.id,
            "display_name": network.displayName,
            "timezone": network.timeZone,
            "currency_code": network.currencyCode,
            "effective_root_ad_unit_id": (
                network.effectiveRootAdUnitId if hasattr(network, "effectiveRootAdUnitId") else None
            ),
        }

        logger.info(f"Retrieved GAM network info for connection {connection_id}: {network_info}")
        return network_info

    except Exception as e:
        logger.error(f"Error getting GAM network info for connection {connection_id}: {e}")
        # Return defaults
        return {
            "network_code": None,
            "network_id": None,
            "display_name": None,
            "timezone": "America/New_York",  # Default fallback
            "currency_code": "USD",
            "effective_root_ad_unit_id": None,
        }


def ensure_network_timezone(tenant_id: str, connection_id: str) -> str:
    """
    Ensure we have the network timezone, fetching and caching it if necessary.

    Returns:
        The network timezone string (fetched or cached)
    """

    # First try to get cached timezone from the connection
    with get_db_session():
        # TODO: Add proper caching once we have a config column in ad_server_connections
        # For now, always fetch from GAM
        logger.info(f"Fetching network timezone from GAM for connection {connection_id}...")
        try:
            network_info = get_gam_network_info(tenant_id, connection_id)
            timezone = network_info.get("timezone", "America/New_York")
            logger.info(f"Got network timezone for connection {connection_id}: {timezone}")
            return timezone
        except Exception as e:
            logger.error(f"Error fetching network timezone for connection {connection_id}: {str(e)}")
            # Default to America/New_York if we can't get the timezone
            return "America/New_York"
