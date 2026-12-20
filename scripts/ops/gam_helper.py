"""Helper functions for a tenant's Google Ad Manager connection."""

import logging

from googleads import ad_manager

from src.adapters.gam.connection import gam_settings, require_gam_settings
from src.core.database.database_session import get_db_session
from src.core.database.repositories.adapter_config import AdapterConfigRepository

logger = logging.getLogger(__name__)


def get_ad_manager_client_for_tenant(tenant_id: str) -> ad_manager.AdManagerClient:
    """A Google Ad Manager client for *tenant_id*, authenticated by its stored connection.

    Built from GAM's settings, read off the tenant's record (``settings_of``), the one way to
    build a client from the tenant's OAuth refresh token or service account. Token problems surface at the first
    API call.

    Raises:
        NoAdapterConfigured: The tenant has no record.
        GAMNotChosen: The tenant's ad server is not GAM.
        AdServerNotConfigured: The tenant has no GAM network code or no credentials.
    """
    from src.adapters.gam.client import GAMClientManager

    with get_db_session() as db_session:
        return GAMClientManager(require_gam_settings(AdapterConfigRepository(db_session, tenant_id))).get_client()


def test_gam_connection(tenant_id: str) -> dict:
    """
    Test the GAM connection for a tenant by making a simple API call.

    Args:
        tenant_id: The tenant ID to test

    Returns:
        A dict with 'success' boolean and 'message' string
    """
    try:
        client = get_ad_manager_client_for_tenant(tenant_id)

        # Try to get the network information as a test
        network_service = client.GetService("NetworkService")
        network = network_service.getCurrentNetwork()

        return {
            "success": True,
            "message": f"Successfully connected to GAM network: {network['displayName']} (ID: {network['id']})",
        }

    except Exception as e:
        return {"success": False, "message": f"GAM connection test failed: {str(e)}"}


def get_gam_network_info(tenant_id: str) -> dict:
    """
    Get GAM network information for a tenant including timezone and currency.

    Returns:
        Dictionary with network information including timezone, currency, etc.
    """
    try:
        client = get_ad_manager_client_for_tenant(tenant_id)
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

        logger.info(f"Retrieved GAM network info for tenant {tenant_id}: {network_info}")
        return network_info

    except Exception as e:
        logger.error(f"Error getting GAM network info for tenant {tenant_id}: {e}")
        # Return defaults
        return {
            "network_code": None,
            "network_id": None,
            "display_name": None,
            "timezone": "America/New_York",  # Default fallback
            "currency_code": "USD",
            "effective_root_ad_unit_id": None,
        }


def ensure_network_timezone(tenant_id: str) -> str:
    """
    Ensure we have the network timezone, fetching and caching it if necessary.

    Returns:
        The network timezone string (fetched or cached)
    """

    # First try to get cached timezone from adapter config
    with get_db_session():
        # TODO: Add proper caching once we have a config column in adapter_config table
        # For now, always fetch from GAM
        logger.info(f"Fetching network timezone from GAM for tenant {tenant_id}...")
        try:
            network_info = get_gam_network_info(tenant_id)
            timezone = network_info.get("timezone", "America/New_York")
            logger.info(f"Got network timezone for tenant {tenant_id}: {timezone}")
            return timezone
        except Exception as e:
            logger.error(f"Error fetching network timezone for tenant {tenant_id}: {str(e)}")
            # Default to America/New_York if we can't get the timezone
            return "America/New_York"


def get_gam_config_for_tenant(tenant_id: str) -> dict:
    """
    Get the GAM configuration for a tenant.

    Args:
        tenant_id: The tenant ID

    Returns:
        A dict with GAM configuration

    Raises:
        NoAdapterConfigured: The tenant has no record.
        GAMNotChosen: The tenant's ad server is not GAM.
    """
    with get_db_session() as db_session:
        settings = gam_settings(AdapterConfigRepository(db_session, tenant_id).find_by_tenant(), tenant_id)

        from src.adapters.gam.settings import OAuth

        return {
            "network_code": settings.network_code,
            "has_refresh_token": isinstance(settings.auth, OAuth),
            "trafficker_id": settings.trafficker_id,
            "manual_approval_required": settings.manual_approval_required,
        }
