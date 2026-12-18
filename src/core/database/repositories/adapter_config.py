"""AdapterConfig repository — tenant-scoped access to adapter configuration.

Centralizes all AdapterConfig database access, plus the GAM targeting config and naming
templates read off a record's columns. It names no adapter: whether a record is a GAM
connection is the GAM package's answer (``src.adapters.gam.connection``).

Decoupled from TenantConfigRepository because the 1:1 tenant-adapter
relationship will become 1:N when multi-adapter support is added.

Core invariant: every query includes tenant_id in the WHERE clause.

Design rules (PR #1171 review):
  1. Fail loudly: get_by_tenant() raises on missing data; find_by_tenant() for
     cases where absence is normal.
  2. Separate query from logic: logic methods accept pre-loaded AdapterConfig,
     never query the DB internally.
  3. No bare except: callers handle specific exceptions.

Introduced in PR #1163, redesigned in PR #1171.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.adapter_id import AdapterId, is_adapter_id
from src.core.database.models import AdapterConfig, Tenant
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import NoAdapterConfigured


class TenantNotConfiguredError(AdCPConfigurationError):
    """A tenant has no ad server: no AdapterConfig row, or one naming no adapter id.

    In the AdCP hierarchy because we define it and we raise it. CONFIGURATION_ERROR
    is what it always meant -- seller-side setup the buyer cannot supply, which the
    pinned enum classifies terminal. The tenant id travels in ``details.tenant_id``
    rather than an interpolated message: AdCPSalesAgentError has no message parameter, so the
    sentence comes from CODE_TABLE.
    """

    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id
        super().__init__(details=ConfigurationDetails(tenant_id=tenant_id))


class AdapterConfigRepository:
    """Tenant-scoped access for adapter configuration.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation.

    Query methods: get_by_tenant (raises), find_by_tenant (Optional).
    Logic methods: accept pre-loaded AdapterConfig, no DB access.
    Write methods: ``find_or_add`` and ``choose_adapter`` add the record when the tenant has
    none; the others raise on a missing config.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Query methods (touch the DB)
    # ------------------------------------------------------------------

    def get_by_tenant(self) -> AdapterConfig:
        """Get the adapter configuration for the tenant.

        Raises:
            TenantNotConfiguredError: If no AdapterConfig row exists for the tenant.
        """
        config = self.find_by_tenant()
        if config is None:
            raise TenantNotConfiguredError(self._tenant_id)
        return config

    def find_by_tenant(self) -> AdapterConfig | None:
        """Get the adapter configuration for the tenant, or None if not configured.

        Use this when absence is a normal case, such as checking whether a tenant has been set
        up yet. Nothing defaults to the mock adapter.
        """
        stmt = select(AdapterConfig).filter_by(tenant_id=self._tenant_id)
        return self._session.scalars(stmt).first()

    def require_adapter_type(self) -> str:
        """The tenant's adapter type, for an admin page that needs one.

        Raises:
            NoAdapterConfigured: The tenant has no AdapterConfig row.
        """
        config = self.find_by_tenant()
        if config is None:
            raise NoAdapterConfigured(f"Tenant {self._tenant_id} has no adapter_config record")
        return config.adapter_type

    # ------------------------------------------------------------------
    # Logic methods (pure — accept pre-loaded config, no DB)
    # ------------------------------------------------------------------

    @staticmethod
    def parse_adapter_id(config: AdapterConfig) -> AdapterId:
        """The adapter id *config* names: the one read of a stored ``adapter_type``.

        Raises:
            TenantNotConfiguredError: The record names no adapter id, in its exact spelling.
        """
        if not is_adapter_id(config.adapter_type):
            raise TenantNotConfiguredError(config.tenant_id)
        return config.adapter_type

    @staticmethod
    def get_gam_targeting_config(config: AdapterConfig) -> dict[str, Any]:
        """Get AXE targeting keys and custom targeting key mappings.

        Returns dict with: axe_include_key, axe_exclude_key, axe_macro_key,
        custom_targeting_keys. All values may be None/empty.

        Pure logic — no DB access. Caller must pass a pre-loaded AdapterConfig.
        """
        return {
            "axe_include_key": config.axe_include_key,
            "axe_exclude_key": config.axe_exclude_key,
            "axe_macro_key": config.axe_macro_key,
            "custom_targeting_keys": config.custom_targeting_keys or {},
        }

    @staticmethod
    def get_gam_naming_templates(config: AdapterConfig) -> tuple[str | None, str | None]:
        """Get GAM order and line item naming templates.

        Returns:
            (order_name_template, line_item_name_template) — either may be None.

        Pure logic — no DB access. Caller must pass a pre-loaded AdapterConfig.
        """
        return (config.gam_order_name_template, config.gam_line_item_name_template)

    # ------------------------------------------------------------------
    # Write methods
    # ------------------------------------------------------------------

    def find_or_add(self, adapter_type: str) -> AdapterConfig:
        """The tenant's record, or a new one naming *adapter_type* when the tenant has none.

        An existing record is returned as it is: its ``adapter_type`` is not changed here. The
        caller writes what it changes and commits.
        """
        config = self.find_by_tenant()
        if config is None:
            config = AdapterConfig(tenant_id=self._tenant_id, adapter_type=adapter_type)
            self._session.add(config)
        return config

    def choose_adapter(self, adapter_type: str) -> AdapterConfig:
        """The tenant's record, now naming *adapter_type*: the operator chose the tenant's ad server.

        The record is created when the tenant has none, and an existing record is switched to
        *adapter_type*. The caller writes the rest of the configuration and commits.
        """
        config = self.find_or_add(adapter_type)
        config.adapter_type = adapter_type
        return config

    def update_custom_targeting_keys(self, keys: dict[str, str]) -> None:
        """Update the cached custom targeting key mappings.

        Does not commit — caller (UoW) handles transaction boundary.

        Raises:
            TenantNotConfiguredError: If no AdapterConfig row exists.
        """
        config = self.get_by_tenant()  # raises if missing
        config.custom_targeting_keys = keys


def list_by_adapter_type(session: Session, adapter_type: str) -> list[tuple[Tenant, AdapterConfig]]:
    """Every tenant whose ``adapter_config`` record names *adapter_type*, active or not.

    Cross-tenant by design, for the jobs and reports that run over every tenant on one ad
    server. The caller names the adapter; this compares the stored string and knows no adapter.
    """
    stmt = (
        select(Tenant, AdapterConfig)
        .join(AdapterConfig, Tenant.tenant_id == AdapterConfig.tenant_id)
        .where(AdapterConfig.adapter_type == adapter_type)
    )
    return list(session.execute(stmt).tuples())


def read_adapter_config(tenant_id: str) -> AdapterConfig | None:
    """Read a tenant's AdapterConfig in a fresh, single-use session, detached
    for use after the session closes.

    The ONE session-owning read for AdapterConfig outside the UoW/impl layer:
    ``adapter_factory.seller_ad_server`` and the GAM admin blueprint route through it
    instead of each opening its own ``get_db_session()`` -- the guard's legitimate
    session home is the repository layer (#1721 M2). ``AdapterConfig`` has no
    relationships and every column is eagerly loaded by the plain SELECT below,
    so ``session.expunge()`` is enough to detach it safely -- no
    ``DetachedInstanceError`` risk on later attribute access.
    """
    from src.core.database.database_session import get_db_session

    with get_db_session() as session:
        config = AdapterConfigRepository(session, tenant_id).find_by_tenant()
        if config is not None:
            session.expunge(config)
        return config
