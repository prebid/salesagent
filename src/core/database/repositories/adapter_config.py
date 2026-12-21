"""AdapterConfig repository — tenant-scoped access to adapter configuration.

Centralizes all AdapterConfig database access. It names no adapter and reads no setting: a
record is an adapter id and a settings document, which the adapter factory reads with the
module's ``Settings`` (``src.core.adapter_factory.settings_of``).

Decoupled from TenantConfigRepository because the 1:1 tenant-adapter
relationship will become 1:N when multi-adapter support is added.

Core invariant: every query includes tenant_id in the WHERE clause.

Design rules:
  1. A missing record is ``None``. What it means is the adapter factory's to say
     (``adapter_factory.AdServerAccount.of``); this module refuses nothing.
  2. No bare except: callers handle specific exceptions.

Introduced in PR #1163, redesigned in PR #1171.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import AdapterConfig, Tenant
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError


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


class AdapterConfigRepository:
    """Tenant-scoped access for adapter configuration.

    All queries filter by tenant_id automatically. Callers cannot bypass
    tenant isolation.

    Query methods: ``find_by_tenant``, and ``find_for_update`` for a change.
    Write method: ``save``, for the adapter factory's ``store_settings`` alone.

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

    def find_by_tenant(self) -> AdapterConfig | None:
        """Get the adapter configuration for the tenant, or None if not configured.

        Use this when absence is a normal case, such as checking whether a tenant has been set
        up yet. Nothing defaults to the mock adapter.
        """
        stmt = select(AdapterConfig).filter_by(tenant_id=self._tenant_id)
        return self._session.scalars(stmt).first()

    def find_for_update(self) -> AdapterConfig | None:
        """The tenant's record as the database holds it now, locked until the caller's transaction ends.

        ``populate_existing`` replaces what the session read earlier: a change is made to the
        record another transaction may have written since, never to an old copy of it. What this
        session changed is flushed first, so the read can't replace it.

        CEILING: a tenant with no record has nothing to lock. Two transactions that both add its
        first record are told apart by the primary key, which refuses the second.
        """
        self._session.flush()
        stmt = select(AdapterConfig).filter_by(tenant_id=self._tenant_id).with_for_update()
        return self._session.scalars(stmt.execution_options(populate_existing=True)).first()

    # ------------------------------------------------------------------
    # Write methods
    # ------------------------------------------------------------------

    def save(self, adapter_type: str, settings: BaseModel) -> None:
        """Write the tenant's record, *adapter_type* and its *settings* together; the caller commits.

        The record is added when the tenant has none. The repository knows nothing of either
        value; only the adapter factory calls this (``store_settings``), which derives the one
        from the other.
        """
        config = self.find_for_update()
        if config is None:
            self._session.add(AdapterConfig(tenant_id=self._tenant_id, adapter_type=adapter_type, config_json=settings))
        else:
            config.adapter_type = adapter_type
            config.config_json = settings


def unsaved_record(tenant_id: str, adapter_type: str, settings: BaseModel) -> AdapterConfig:
    """A record of *tenant_id* naming *adapter_type* with *settings*, as :meth:`AdapterConfigRepository.save`
    writes one, held in memory and never added to a session: settings tried before they are saved."""
    return AdapterConfig(tenant_id=tenant_id, adapter_type=adapter_type, config_json=settings)


def read_active_sellers(*, include_inactive: bool = False) -> list[tuple[str, str, AdapterConfig | None]]:
    """Every active tenant's id and name, with its ``adapter_config`` record or ``None`` when it has none.

    *include_inactive* adds the inactive tenants, for a report on every tenant (``check_tenants.py``).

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
        .order_by(Tenant.tenant_id)
    )
    if not include_inactive:
        stmt = stmt.where(Tenant.is_active.is_(True))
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
