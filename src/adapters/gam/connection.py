"""Whether a tenant's ad-server record is a Google Ad Manager connection, and the reads that need one.

The GAM package answers these, not the data layer: ``AdapterConfigRepository`` stores
``adapter_type`` as a plain string and names no adapter (#2523). ``_is_gam`` is the one
comparison that decides a record is GAM.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from src.adapters.gam import build_gam_config_from_adapter
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.database.models import AdapterConfig, Tenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository, list_by_adapter_type
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import GAMNotConnected


def _is_gam(config: AdapterConfig) -> bool:
    """Whether *config* names the Google Ad Manager adapter."""
    return config.adapter_type == GoogleAdManager.id


def has_gam_credentials(config: AdapterConfig) -> bool:
    """Check if the config has valid GAM credentials (OAuth or service account).

    This is the single source of truth for validation gates. Replaces scattered
    inline checks like ``if not adapter_config.gam_refresh_token``.

    Pure logic — no DB access. Caller must pass a pre-loaded AdapterConfig. Reads whether a
    credential is stored, never decrypts one: a key this deployment cannot decrypt fails
    where the client is built, for that tenant alone.
    """
    if not _is_gam(config):
        return False
    return bool(config._gam_refresh_token or config._gam_service_account_json)


def is_gam_connected(config: AdapterConfig) -> bool:
    """Whether *config* is a GAM connection: a network code and credentials (``has_gam_credentials``)."""
    return bool(config.gam_network_code) and has_gam_credentials(config)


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


def get_gam_config(config: AdapterConfig) -> dict[str, Any]:
    """Build GAM config dict suitable for GoogleAdManager / GAMAuthManager.

    Delegates to ``build_gam_config_from_adapter()`` — the canonical builder
    that handles both OAuth and service account auth methods.

    Pure logic — no DB access. Caller must pass a pre-loaded AdapterConfig.

    Raises:
        AdCPConfigurationError: The record does not name the GAM adapter.
    """
    if not _is_gam(config):
        raise AdCPConfigurationError(
            internal_detail=ValueError(
                f"Tenant {config.tenant_id!r} is not a GAM adapter (adapter_type={config.adapter_type!r})"
            )
        )
    return build_gam_config_from_adapter(config)


def list_gam_tenants(session: Session) -> list[tuple[Tenant, AdapterConfig]]:
    """Every tenant whose ``adapter_config`` record names GAM, active or not, connected or not.

    Cross-tenant by design, for the sync API's tenant list and stale-sync report.
    """
    return list_by_adapter_type(session, GoogleAdManager.id)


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
