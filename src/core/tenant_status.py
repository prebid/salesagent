"""Tenant readiness derived from the registered connection's stored inputs."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.database.repositories.tenant_lookup import TenantLookupRepository
from src.core.exceptions import AdCPConfigurationError

if TYPE_CHECKING:
    from src.adapters.base import AdServerAdapter

logger = logging.getLogger(__name__)


def connection_configuration(row: AdapterConfig | None) -> tuple[type[AdServerAdapter] | None, list[str]]:
    """The connection class and missing input names, without constructing a vendor client."""
    from src.adapters import get_adapter_class

    if row is None or not row.adapter_type:
        return None, ["No ad server selected"]
    try:
        key, config = AdapterConfigRepository.decode_connection(row)
        adapter = get_adapter_class(key)
        readiness = adapter.connection_readiness(config)
    except AdCPConfigurationError:
        return None, ["Ad server is not registered or its stored connection configuration is invalid"]
    return adapter, list(readiness.missing_fields)


def is_tenant_ad_server_configured(tenant_id: str) -> bool:
    """Whether the active tenant's registered connection has its required live inputs."""
    return bool(get_tenant_status(tenant_id)["is_configured"])


def get_tenant_status(tenant_id: str) -> dict:
    """Get tenant existence, activity, canonical adapter type and missing configuration."""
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
            tenant = TenantLookupRepository(session).find_by_id(tenant_id)
            if tenant is None:
                missing_config.append("Tenant does not exist")
                return status
            status["exists"] = True
            status["is_active"] = tenant.is_active
            if not tenant.is_active:
                missing_config.append("Tenant is not active")
                return status
            row = tenant.adapter_config
            adapter, missing = connection_configuration(row)
            status["has_adapter"] = bool(row and row.adapter_type)
            status["adapter_type"] = adapter.key if adapter else row.adapter_type if row else None
            missing_config.extend(field.replace("_", " ") for field in missing)
            status["is_configured"] = not missing_config
    except Exception:
        logger.exception("Error getting tenant status for %s", tenant_id)
        missing_config.append("Unable to read connection configuration")
    return status
