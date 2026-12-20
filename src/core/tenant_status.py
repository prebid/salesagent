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

    Raises:
        AdCPConfigurationError: The ad server's stored settings do not validate.
    """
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
