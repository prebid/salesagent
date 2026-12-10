"""Tenant status checking utilities.

Used to determine if a tenant is ready to accept agent requests.
"""

import logging

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.adapters.onboarding import connection_readiness
from src.core.database.database_session import get_db_session
from src.core.database.models import Tenant

logger = logging.getLogger(__name__)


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

            return any(connection_readiness(connection)[0] for connection in tenant.connections)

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
            checks = [connection_readiness(connection)[1] for connection in connections]
            status["is_configured"] = any(not check for check in checks)
            if not status["is_configured"]:
                missing_config.extend(dict.fromkeys(reason for check in checks for reason in check))

    except Exception as e:
        logger.error(f"Error getting tenant status for {tenant_id}: {e}", exc_info=True)
        missing_config.append(f"Error: {str(e)}")

    return status
