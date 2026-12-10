"""Tenant status checking utilities.

Used to determine if a tenant is ready to accept agent requests.
"""

import logging

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig, Tenant

logger = logging.getLogger(__name__)


def _connection_readiness(connection: AdapterConfig) -> tuple[bool, list[str]]:
    """Check the stored onboarding facts without decrypting credentials or contacting the vendor."""
    missing = []
    key = connection.adapter_type
    if key in {"gam", "google_ad_manager"}:
        authenticated = bool(
            connection._gam_refresh_token
            or (connection._gam_service_account_json and connection.gam_service_account_email)
        )
        if not authenticated:
            missing.append("GAM authentication not configured (OAuth or service account required)")
        if not connection.gam_network_code:
            missing.append("GAM network code not set")
        return authenticated, missing
    if key == "kevel":
        if not connection.kevel_api_key:
            missing.append("Kevel API key not set")
        if not connection.kevel_network_id:
            missing.append("Kevel network ID not set")
    if key in {"triton", "triton_digital"} and not connection.triton_api_key:
        missing.append("Triton API key not set")
    return bool(key and key != "mock" and not missing), missing


def is_tenant_ad_server_configured(tenant_id: str) -> bool:
    """Whether an active tenant has a connection ready to serve a production request."""
    try:
        with get_db_session() as session:
            # Load the configured connections together.
            stmt = (
                select(Tenant).options(selectinload(Tenant.connections)).filter_by(tenant_id=tenant_id, is_active=True)
            )
            tenant = session.scalars(stmt).first()

            if not tenant:
                logger.warning(f"Tenant {tenant_id} not found or inactive")
                return False

            return any(_connection_readiness(connection)[0] for connection in tenant.connections)

    except Exception as e:
        logger.error(f"Error checking tenant {tenant_id} configuration: {e}", exc_info=True)
        return False


def get_tenant_status(tenant_id: str) -> dict:
    """
    Get detailed status information for a tenant.

    Returns:
        dict with keys:
        - exists: bool
        - is_active: bool
        - has_adapter: bool
        - adapter_type: str | None
        - is_configured: bool (ready to accept requests)
        - missing_config: list[str] (what's missing)
    """
    missing_config: list[str] = []
    status: dict[str, bool | str | list[str] | None] = {
        "exists": False,
        "is_active": False,
        "has_adapter": False,
        "adapter_type": None,
        "is_configured": False,
        "missing_config": missing_config,
    }

    try:
        with get_db_session() as session:
            # Load the configured connections together.
            stmt = select(Tenant).options(selectinload(Tenant.connections)).filter_by(tenant_id=tenant_id)
            tenant = session.scalars(stmt).first()

            if not tenant:
                missing_config.append("Tenant does not exist")
                return status

            status["exists"] = True
            status["is_active"] = tenant.is_active

            if not tenant.is_active:
                missing_config.append("Tenant is not active")
                return status

            connections = tenant.connections
            if not connections:
                missing_config.append("No ad server selected")
                return status

            status["has_adapter"] = True
            types = {connection.adapter_type for connection in connections}
            status["adapter_type"] = next(iter(types)) if len(types) == 1 else None
            checks = [_connection_readiness(connection)[1] for connection in connections]
            status["is_configured"] = any(not check for check in checks)
            if not status["is_configured"]:
                missing_config.extend(dict.fromkeys(reason for check in checks for reason in check))

    except Exception as e:
        logger.error(f"Error getting tenant status for {tenant_id}: {e}", exc_info=True)
        missing_config.append(f"Error: {str(e)}")

    return status
