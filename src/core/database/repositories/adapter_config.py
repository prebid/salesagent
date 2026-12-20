"""AdapterConfig repository — tenant-scoped access to adapter configuration.

Centralizes all AdapterConfig database access. It names no adapter and reads no setting: a
record is an adapter id and a settings document, which the adapter factory reads with the
module's ``Settings`` (``src.core.adapter_factory.settings_of``).

Decoupled from TenantConfigRepository because the 1:1 tenant-adapter
relationship will become 1:N when multi-adapter support is added.

Core invariant: every query includes tenant_id in the WHERE clause.

Design rules (PR #1171 review):
  1. Fail loudly: get_by_tenant() raises on missing data; find_by_tenant() for
     cases where absence is normal.
  2. No bare except: callers handle specific exceptions.

Introduced in PR #1163, redesigned in PR #1171.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, attributes

from src.core.database.models import AdapterConfig, Tenant
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import NoAdapterConfigured


class TenantNotConfiguredError(AdCPConfigurationError):
    """A tenant has no ad server: no AdapterConfig row, or one naming no registered adapter.

    In the AdCP hierarchy because we define it and we raise it. CONFIGURATION_ERROR
    is what it always meant -- seller-side setup the buyer cannot supply, which the
    pinned enum classifies terminal. The tenant id travels in ``details.tenant_id``
    rather than an interpolated message: AdCPSalesAgentError has no message parameter, so the
    sentence comes from CODE_TABLE.
    """

    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id
        super().__init__(details=ConfigurationDetails(tenant_id=tenant_id))


class UnknownAdServerError(TenantNotConfiguredError):
    """A tenant's record names an ad server the adapter registry doesn't hold.

    Raised by the adapter factory's registry lookup alone. A tool answers it through its base,
    CONFIGURATION_ERROR; an operator page answers it as its own refusal (``AdServerNotAvailable``),
    since "no adapter configured" is false for a record that names one.
    """


class AdapterConfigRepository:
    """Tenant-scoped access for adapter configuration.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation.

    Query methods: get_by_tenant (raises), find_by_tenant (Optional).
    Write methods: ``find_or_add`` and ``choose_adapter`` add the record when the tenant has
    none; ``store_settings`` writes a record's settings document.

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
    # Write methods
    # ------------------------------------------------------------------

    def find_or_add(self, adapter_type: str) -> AdapterConfig:
        """The tenant's record, or a new one naming *adapter_type* when the tenant has none.

        An existing record is returned as it is: its ``adapter_type`` is not changed here. The
        caller writes what it changes and commits.
        """
        config = self.find_by_tenant()
        if config is None:
            # The adapter's defaults: an empty settings document, as the column's default.
            config = AdapterConfig(tenant_id=self._tenant_id, adapter_type=adapter_type, config_json={})
            self._session.add(config)
        return config

    def choose_adapter(self, adapter_type: str) -> AdapterConfig:
        """The tenant's record, now naming *adapter_type*: the operator chose the tenant's ad server.

        The record is created when the tenant has none. An existing record switched to another
        *adapter_type* starts that adapter's settings afresh: the stored document belongs to the
        adapter the record named. The caller writes the rest of the configuration and commits.
        """
        config = self.find_or_add(adapter_type)
        if config.adapter_type != adapter_type:
            config.adapter_type = adapter_type
            config.config_json = {}
        return config

    @staticmethod
    def store_settings_document(config: AdapterConfig, settings: BaseModel) -> None:
        """Store *settings* as *config*'s settings document. The caller commits.

        The repository stores the document and knows nothing of it. Only the adapter factory
        calls this (``store_settings``), after checking that the settings are those of the adapter
        the record names; it reads them back with the module's ``Settings`` (``settings_of``).
        """
        config.config_json = settings
        attributes.flag_modified(config, "config_json")


def read_active_sellers() -> list[tuple[str, str, AdapterConfig | None]]:
    """Every active tenant's id and name, with its ``adapter_config`` record or ``None`` when it has none.

    Cross-tenant by design, for the jobs that run over every seller: the adapter factory turns
    each record into the seller's ad server or that seller's refusal
    (``adapter_factory.seller_ad_servers_doing``). Read in a short session of its own, which
    closes before the job writes anything; the records are detached as ``read_adapter_config``
    detaches one. This reads rows and knows no adapter.
    """
    from src.core.database.database_session import get_db_session

    stmt = (
        select(Tenant.tenant_id, Tenant.name, AdapterConfig)
        .outerjoin(AdapterConfig, Tenant.tenant_id == AdapterConfig.tenant_id)
        .where(Tenant.is_active.is_(True))
        .order_by(Tenant.tenant_id)
    )
    rows: list[tuple[str, str, AdapterConfig | None]] = []
    with get_db_session() as session:
        for tenant_id, name, config in session.execute(stmt).tuples():
            if config is not None:
                session.expunge(config)
            rows.append((tenant_id, name, config))
    return rows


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
