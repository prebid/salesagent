"""Whether a tenant's ad-server record is a Google Ad Manager connection, and the reads that need one.

The GAM package answers these, not the data layer: ``AdapterConfigRepository`` stores
``adapter_type`` as a plain string and names no adapter (#2523). ``_is_gam`` is the one
comparison that decides a record is GAM.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.adapters import gam
from src.core.database.models import AdapterConfig, Tenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository, list_by_adapter_type
from src.core.operator_errors import GAMNotChosen, GAMNotConnected


def _is_gam(config: AdapterConfig) -> bool:
    """Whether *config* names the Google Ad Manager adapter."""
    return config.adapter_type == gam.ID


def has_gam_credentials(config: AdapterConfig) -> bool:
    """Whether *config* is GAM's and its settings hold a credential (OAuth or service account).

    Reads whether a credential is stored, never decrypts one: a key this deployment cannot
    decrypt fails where the client is built, for that tenant alone.
    """
    from src.core.adapter_factory import settings_of

    return _is_gam(config) and settings_of(gam, config).auth is not None


def is_gam_connected(config: AdapterConfig) -> bool:
    """Whether *config* is a GAM connection: GAM's settings hold a network code and a credential."""
    from src.core.adapter_factory import settings_of

    return _is_gam(config) and settings_of(gam, config).is_connected()


def gam_record(repo: AdapterConfigRepository) -> AdapterConfig:
    """The tenant's record to write GAM's settings to: a new GAM record when the tenant has none.

    Raises:
        GAMNotChosen: The tenant's record names another adapter, whose settings it holds.
    """
    config = repo.find_or_add(gam.ID)
    if not _is_gam(config):
        raise GAMNotChosen(f"Tenant {repo.tenant_id}'s ad server is {config.adapter_type!r}")
    return config


def require_gam_config(repo: AdapterConfigRepository) -> AdapterConfig:
    """The tenant's GAM adapter configuration, with a network code and credentials.

    The one gate for every request that needs the tenant's GAM connection.

    Raises:
        GAMNotConnected: If the tenant has no AdapterConfig row, its adapter is not GAM,
            or the row stores no network code or no credentials.
    """
    config = repo.find_by_tenant()
    if config is None or not is_gam_connected(config):
        raise GAMNotConnected(f"Tenant {repo.tenant_id} has no GAM connection")
    return config


def list_gam_tenants(session: Session) -> list[tuple[Tenant, AdapterConfig]]:
    """Every tenant whose ``adapter_config`` record names GAM, active or not, connected or not.

    Cross-tenant by design, for the sync API's tenant list and stale-sync report.
    """
    return list_by_adapter_type(session, gam.ID)


def list_gam_connected_tenants(session: Session) -> list[tuple[Tenant, AdapterConfig]]:
    """Every active tenant with a GAM connection, with its adapter configuration.

    Cross-tenant by design, for the jobs that run over all GAM tenants. A tenant is
    connected by the rule ``require_gam_config`` refuses by (``is_gam_connected``), so a
    tenant on a service account is listed as one on an OAuth refresh token is.
    """
    return [
        (tenant, config)
        for tenant, config in list_gam_tenants(session)
        if tenant.is_active and is_gam_connected(config)
    ]
