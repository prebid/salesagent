"""Tenant status checking utilities.

Used to determine if a tenant is ready to accept agent requests. Whether a tenant's ad server
is configured is its adapter's answer, from the adapter's settings (``is_configured``): this
module never asks which adapter the tenant uses. A tenant with no ad server has none configured.
"""

import logging

from sqlalchemy import select

from src.core.adapter_factory import seller_ad_server
from src.core.database.database_session import get_db_session
from src.core.database.models import Tenant
from src.core.database.repositories.adapter_config import TenantNotConfiguredError

logger = logging.getLogger(__name__)


def is_tenant_ad_server_configured(tenant_id: str) -> bool:
    """Whether the tenant is active and its ad server is configured, by its adapter's answer.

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
        try:
            configured = seller_ad_server(tenant_id).settings.is_configured()
        except TenantNotConfiguredError:
            configured = False
        if not configured:
            logger.info(f"Tenant {tenant_id} has no configured ad server")
        return configured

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
            tenant = session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
            if not tenant:
                missing_config.append("Tenant does not exist")
                return status
            status["exists"] = True
            status["is_active"] = tenant.is_active
            adapter_type = tenant.adapter_type

        if not status["is_active"]:
            missing_config.append("Tenant is not active")
            return status

        try:
            account = seller_ad_server(tenant_id)
        except TenantNotConfiguredError:
            missing_config.append("No ad server selected")
            return status

        status["has_adapter"] = True
        status["adapter_type"] = adapter_type
        if not account.settings.is_configured():
            missing_config.append("Ad server not configured")
        status["is_configured"] = len(missing_config) == 0

    except Exception as e:
        logger.error(f"Error getting tenant status for {tenant_id}: {e}", exc_info=True)
        missing_config.append(f"Error: {str(e)}")

    return status
