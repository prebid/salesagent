"""Tenant status checking utilities.

Used to determine if a tenant is ready to accept agent requests.
"""

import logging

from sqlalchemy import select

from src.core.database.database_session import get_db_session
from src.core.database.models import AdServerConnection, Tenant
from src.core.helpers.adapter_helpers import seller_connections

logger = logging.getLogger(__name__)


def is_tenant_ad_server_configured(tenant_id: str) -> bool:
    """
    Check if tenant has a properly configured ad server.

    A tenant is considered configured if:
    - For GAM: OAuth token OR service account credentials exist
    - For Kevel: API key exists
    - For Mock: Always configured
    - For Triton: API key exists
    - For others: Adapter config exists

    Args:
        tenant_id: Tenant ID to check

    Returns:
        True if ad server is configured and ready, False otherwise
    """
    try:
        with get_db_session() as session:
            tenant = session.scalars(select(Tenant).filter_by(tenant_id=tenant_id, is_active=True)).first()
            if not tenant:
                logger.warning(f"Tenant {tenant_id} not found or inactive")
                return False
        # Read after the session above closes: seller_connections opens its own.
        connections = seller_connections(tenant_id)
        if not connections:
            logger.info(f"Tenant {tenant_id} has no ad-server connection")
            return False
        # Seller-wide: every connection the tenant runs is ready.
        return all(_connection_is_configured(tenant_id, connection) for connection in connections)

    except Exception as e:
        logger.error(f"Error checking tenant {tenant_id} configuration: {e}", exc_info=True)
        return False


def _connection_is_configured(tenant_id: str, connection: AdServerConnection) -> bool:
    """Whether *connection* carries what its adapter needs to accept requests."""
    adapter_type = connection.adapter_type

    if adapter_type == "google_ad_manager":
        # GAM requires either OAuth refresh token OR service account credentials
        has_oauth = bool(connection._gam_refresh_token)
        # Check encrypted field directly (more efficient than decrypting just to check existence)
        has_service_account = bool(connection._gam_service_account_json and connection.gam_service_account_email)
        has_auth = has_oauth or has_service_account
        if not has_auth:
            logger.info(
                f"Tenant {tenant_id} GAM adapter missing authentication "
                "(needs OAuth token or service account credentials)"
            )
        return has_auth

    elif adapter_type == "kevel":
        # Kevel requires API key and network ID
        has_credentials = bool(connection.kevel_api_key and connection.kevel_network_id)
        if not has_credentials:
            logger.info(f"Tenant {tenant_id} Kevel adapter missing credentials")
        return has_credentials

    elif adapter_type == "mock":
        # Mock adapter is NOT considered configured for production use
        # Users should configure a real ad server (GAM, Kevel, etc.)
        return False

    elif adapter_type == "triton":
        # Triton requires API key
        has_key = bool(connection.triton_api_key)
        if not has_key:
            logger.info(f"Tenant {tenant_id} Triton adapter missing API key")
        return has_key

    else:
        # Unknown adapter type - consider it configured if it has a type
        logger.warning(f"Unknown adapter type '{adapter_type}' for tenant {tenant_id}")
        return True
