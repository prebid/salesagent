"""GAM's own reads of the tenant's record: GAM's settings, or the refusal of the record's state.

GAM's sign-in writes GAM's settings to the tenant's record (``gam_record``). GAM-only work
(Test Connection, the service account, the management API's GAM fields) reads them with
:func:`gam_settings`, and the inventory and orders sync with :func:`require_gam_settings`, until
their ad-server work moves behind adapter operations with the typed inventory and order models
(the products-and-inventory step). Each state of the record has one refusal: no record,
``NoAdapterConfigured``; another adapter, ``GAMNotChosen``; GAM not configured,
``AdServerNotConfigured``.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from src.adapters import gam
from src.core.database.models import AdapterConfig, Tenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository, list_by_adapter_type
from src.core.operator_errors import AdServerNotConfigured, GAMNotChosen, NoAdapterConfigured


def gam_settings(config: AdapterConfig | None, tenant_id: str) -> gam.Settings:
    """GAM's settings on *tenant_id*'s record *config*: the one read of them for GAM-only work.

    Raises:
        NoAdapterConfigured: The tenant has no record.
        GAMNotChosen: The record names another adapter.
        AdCPConfigurationError: GAM's stored settings do not validate.
    """
    from src.core.adapter_factory import settings_of

    if config is None:
        raise NoAdapterConfigured(f"Tenant {tenant_id} has no adapter_config record")
    if config.adapter_type != gam.ID:
        raise GAMNotChosen(f"Tenant {tenant_id}'s ad server is {config.adapter_type!r}")
    return settings_of(gam, config)


def gam_record(repo: AdapterConfigRepository) -> AdapterConfig:
    """The tenant's record to write GAM's settings to: a new GAM record when the tenant has none.

    Raises:
        GAMNotChosen: The tenant's record names another adapter, whose settings it holds.
    """
    config = repo.find_or_add(gam.ID)
    if config.adapter_type != gam.ID:
        raise GAMNotChosen(f"Tenant {repo.tenant_id}'s ad server is {config.adapter_type!r}")
    return config


def require_gam_settings(repo: AdapterConfigRepository) -> gam.Settings:
    """GAM's settings on the tenant's record, configured: the gate for GAM's inventory and orders sync.

    Raises:
        NoAdapterConfigured: The tenant has no record.
        GAMNotChosen: The record names another adapter.
        AdServerNotConfigured: GAM's settings hold no network code or no credential.
        AdCPConfigurationError: GAM's stored settings do not validate.
    """
    settings = gam_settings(repo.find_by_tenant(), repo.tenant_id)
    if not settings.is_configured():
        raise AdServerNotConfigured(f"Tenant {repo.tenant_id}'s Google Ad Manager is not configured")
    return settings


def list_gam_connected_tenants(session: Session) -> list[tuple[Tenant, AdapterConfig]]:
    """Every active tenant with a GAM connection, with its adapter configuration.

    Cross-tenant by design, for the scheduled inventory sync. A tenant is connected by the rule
    ``require_gam_settings`` refuses by, so a tenant on a service account is listed as one on an
    OAuth refresh token is.
    """
    from src.core.adapter_factory import settings_of

    return [
        (tenant, config)
        for tenant, config in list_by_adapter_type(session, gam.ID)
        if tenant.is_active and settings_of(gam, config).is_configured()
    ]
