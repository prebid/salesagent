"""Tenant status checking utilities.

Used to determine if a tenant is ready to accept agent requests. Whether a tenant's ad server
is configured is its adapter's answer, from the adapter's settings (``is_configured``): this
module never asks which adapter the tenant uses. A tenant with no ad server is refused.
"""

import logging

from src.core.adapter_factory import seller_ad_server
from src.core.database.database_session import get_db_session
from src.core.database.repositories.tenant_lookup import TenantLookupRepository

logger = logging.getLogger(__name__)


def is_tenant_ad_server_configured(tenant_id: str) -> bool:
    """Whether the tenant is active and its ad server is configured, by its adapter's answer.

    Args:
        tenant_id: Tenant ID to check

    Returns:
        True if ad server is configured and ready, False otherwise

    Raises:
        TenantNotConfiguredError: The tenant has no ad server, or its record names one the
            registry doesn't hold (owner ruling 2026-12-20).
        AdCPConfigurationError: The ad server's stored settings do not validate.
    """
    with get_db_session() as session:
        active = TenantLookupRepository(session).find_active_by_id(tenant_id) is not None
    if not active:
        logger.warning("Tenant %s not found or inactive", tenant_id)
        return False
    configured = seller_ad_server(tenant_id).settings.is_configured()
    if not configured:
        logger.info("Tenant %s has no configured ad server", tenant_id)
    return configured
