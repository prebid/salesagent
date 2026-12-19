"""The GAM record reads that GAM's own sign-in and its inventory and orders sync still make.

GAM's sign-in writes GAM's settings to the tenant's record (``gam_record``). The inventory and
orders sync still build a GAM client from the record (``require_gam_config``,
``list_gam_connected_tenants``) until their ad-server work moves behind adapter operations,
which needs a typed inventory and order model (#2523). Every other host site asks the tenant's
adapter, through the factory, and never which adapter a record names.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.adapters import gam
from src.core.database.models import AdapterConfig, Tenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository, list_by_adapter_type
from src.core.operator_errors import AdServerNotConfigured, GAMNotChosen


def _is_configured_gam(config: AdapterConfig) -> bool:
    """Whether *config* names GAM and GAM's settings configure it (``Settings.is_configured``)."""
    from src.core.adapter_factory import settings_of

    return config.adapter_type == gam.ID and settings_of(gam, config).is_configured()


def gam_record(repo: AdapterConfigRepository) -> AdapterConfig:
    """The tenant's record to write GAM's settings to: a new GAM record when the tenant has none.

    Raises:
        GAMNotChosen: The tenant's record names another adapter, whose settings it holds.
    """
    config = repo.find_or_add(gam.ID)
    if config.adapter_type != gam.ID:
        raise GAMNotChosen(f"Tenant {repo.tenant_id}'s ad server is {config.adapter_type!r}")
    return config


def require_gam_config(repo: AdapterConfigRepository) -> AdapterConfig:
    """The tenant's GAM adapter configuration, with a network code and credentials.

    The gate for the GAM inventory and orders sync, which build a GAM client from the record.

    Raises:
        AdServerNotConfigured: If the tenant has no AdapterConfig row, its adapter is not GAM,
            or GAM's settings hold no network code or no credential.
    """
    config = repo.find_by_tenant()
    if config is None or not _is_configured_gam(config):
        raise AdServerNotConfigured(f"Tenant {repo.tenant_id} has no GAM connection")
    return config


def list_gam_connected_tenants(session: Session) -> list[tuple[Tenant, AdapterConfig]]:
    """Every active tenant with a GAM connection, with its adapter configuration.

    Cross-tenant by design, for the scheduled inventory sync. A tenant is connected by the rule
    ``require_gam_config`` refuses by, so a tenant on a service account is listed as one on an
    OAuth refresh token is.
    """
    return [
        (tenant, config)
        for tenant, config in list_by_adapter_type(session, gam.ID)
        if tenant.is_active and _is_configured_gam(config)
    ]
