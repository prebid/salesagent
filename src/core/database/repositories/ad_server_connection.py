"""Ad-server connection repository: tenant-scoped access to a tenant's connections.

RFC #2529 §3 "Connections and placements". A tenant has ad-server connections and each
product names one (``products.connection_id``). Which connection serves a product, a buy or
an operator view is decided in ``src/core/helpers/adapter_helpers.py``; this module only
reads and writes the rows, always within one tenant.

Query methods read by ``connection_id``; nothing here lists a tenant's connections except
``list_tenant_connections`` and ``read_tenant_connections``, which only ``adapter_helpers`` may
import. Logic methods take a
loaded connection and touch no database. Write methods do not commit: the caller's unit of
work owns the transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from src.core.database.models import AdServerConnection, Tenant
from src.core.database.repositories.base import Repository
from src.core.operator_errors import ConnectionNotFound, GAMNotConnected


class ConnectionRepository(Repository):
    """A tenant's ad-server connections. Every query filters by the tenant.

    A connection id comes from an operator's route or from a product, whose foreign key
    guarantees the row; a missing one is the operator's :class:`ConnectionNotFound`.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = ConnectionNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # Query methods
    # ------------------------------------------------------------------

    def find(self, connection_id: str) -> AdServerConnection | None:
        """The tenant's connection *connection_id*, or ``None``."""
        return self._session.scalars(
            select(AdServerConnection).filter_by(tenant_id=self._tenant_id, connection_id=connection_id)
        ).first()

    def get(self, connection_id: str) -> AdServerConnection:
        """The tenant's connection *connection_id*.

        Raises:
            ConnectionNotFound: The tenant has no such connection.
        """
        return self.require(self.find, connection_id)

    def get_many(self, connection_ids: Iterable[str]) -> list[AdServerConnection]:
        """The tenant's connections named by *connection_ids*, each once, ordered by id.

        Raises:
            ConnectionNotFound: The tenant lacks one of them.
        """
        wanted = sorted(set(connection_ids))
        found = list(
            self._session.scalars(
                select(AdServerConnection)
                .where(AdServerConnection.tenant_id == self._tenant_id)
                .where(AdServerConnection.connection_id.in_(wanted))
                .order_by(AdServerConnection.connection_id)
            )
        )
        if len(found) != len(wanted):
            raise ConnectionNotFound(f"tenant {self._tenant_id} lacks one of the connections {wanted!r}")
        return found

    def require_gam(self, connection_id: str) -> AdServerConnection:
        """The tenant's connection *connection_id*, which must be a GAM network with credentials.

        Raises:
            GAMNotConnected: The connection is missing, is not GAM, or stores no network code
                or no credentials.
        """
        connection = self._session.scalars(
            select(AdServerConnection).filter_by(tenant_id=self._tenant_id, connection_id=connection_id)
        ).first()
        if connection is None or not self.is_gam_connected(connection):
            raise GAMNotConnected(f"Tenant {self._tenant_id} connection {connection_id} is not a GAM connection")
        return connection

    # ------------------------------------------------------------------
    # Logic methods (pure: take a loaded connection, no DB)
    # ------------------------------------------------------------------

    @classmethod
    def is_gam_connected(cls, connection: AdServerConnection) -> bool:
        """Whether *connection* is a GAM connection: a network code and credentials."""
        return bool(connection.gam_network_code) and cls.has_gam_credentials(connection)

    @staticmethod
    def has_gam_credentials(connection: AdServerConnection) -> bool:
        """Whether *connection* stores GAM credentials (OAuth or service account).

        Reads whether a credential is stored, never decrypts one: a key this deployment
        cannot decrypt fails where the client is built, for that connection alone.
        """
        if connection.adapter_type != "google_ad_manager":
            return False
        return bool(connection._gam_refresh_token or connection._gam_service_account_json)

    @staticmethod
    def get_gam_config(connection: AdServerConnection) -> dict[str, Any]:
        """The GAM config dict ``GoogleAdManager`` and ``GAMAuthManager`` take.

        Delegates to ``build_gam_config_from_adapter()``, the one builder for both auth methods.

        Raises:
            ValueError: The connection is not a GAM connection.
        """
        if connection.adapter_type != "google_ad_manager":
            raise ValueError(
                f"Connection {connection.connection_id!r} is not a GAM adapter (adapter_type={connection.adapter_type!r})"
            )

        from src.adapters.gam import build_gam_config_from_adapter

        return build_gam_config_from_adapter(connection)

    @staticmethod
    def get_gam_targeting_config(connection: AdServerConnection) -> dict[str, Any]:
        """The AXE targeting keys and the custom targeting key ids; any value may be empty."""
        return {
            "axe_include_key": connection.axe_include_key,
            "axe_exclude_key": connection.axe_exclude_key,
            "axe_macro_key": connection.axe_macro_key,
            "custom_targeting_keys": connection.custom_targeting_keys or {},
        }

    @staticmethod
    def get_gam_naming_templates(connection: AdServerConnection) -> tuple[str | None, str | None]:
        """``(order_name_template, line_item_name_template)``; either may be None."""
        return (connection.gam_order_name_template, connection.gam_line_item_name_template)

    # ------------------------------------------------------------------
    # Write methods (no commit)
    # ------------------------------------------------------------------

    def create(self, adapter_type: str, **fields: Any) -> AdServerConnection:
        """Add a connection of *adapter_type* to the tenant, with the connection *fields* given."""
        connection = AdServerConnection(tenant_id=self._tenant_id, adapter_type=adapter_type, **fields)
        self._session.add(connection)
        return connection

    def update_custom_targeting_keys(self, connection_id: str, keys: dict[str, str]) -> None:
        """Store the GAM custom targeting key ids discovered for *connection_id*."""
        self.get(connection_id).custom_targeting_keys = keys


def list_gam_connections(session: Session, *, connected_only: bool = True) -> list[tuple[Tenant, AdServerConnection]]:
    """Every GAM connection of an active tenant, with its tenant.

    Cross-tenant by design, for the jobs that run over every GAM network. With
    *connected_only*, a connection is listed by the rule ``require_gam`` refuses by
    (``is_gam_connected``), so one on a service account is listed as one on an OAuth refresh
    token is; without it, every connection whose adapter type is GAM is listed.
    """
    stmt = (
        select(Tenant, AdServerConnection)
        .join(AdServerConnection, Tenant.tenant_id == AdServerConnection.tenant_id)
        .where(Tenant.is_active, AdServerConnection.adapter_type == "google_ad_manager")
        .order_by(AdServerConnection.connection_id)
    )
    return [
        (tenant, connection)
        for tenant, connection in session.execute(stmt).tuples()
        if not connected_only or ConnectionRepository.is_gam_connected(connection)
    ]


def read_connections(tenant_id: str, connection_ids: Iterable[str]) -> list[AdServerConnection]:
    """The tenant's connections *connection_ids*, read in a fresh session and detached.

    The one session-owning read of a connection, for ``adapter_helpers``, which runs where no
    unit of work is open. A caller holding a unit of work reads through ``uow.connections``
    instead: the first ``get_db_session()`` opened inside an open unit closes that unit's
    session (#1644, #2647). The connection has no relationship the caller reads, and the plain
    SELECT loads every column, so ``expunge`` detaches it safely.
    """
    from src.core.database.database_session import get_db_session

    with get_db_session() as session:
        connections = ConnectionRepository(session, tenant_id).get_many(connection_ids)
        for connection in connections:
            session.expunge(connection)
        return connections


def has_live_connection() -> ColumnElement[bool]:
    """SQL predicate on ``Tenant``: the tenant has a connection to a real ad server, not the mock.

    For tenant listings that filter by whether a seller has configured an ad server.
    """
    return (
        select(AdServerConnection.connection_id)
        .where(AdServerConnection.tenant_id == Tenant.tenant_id, AdServerConnection.adapter_type != "mock")
        .exists()
    )


def list_tenant_connections(session: Session, tenant_id: str) -> list[AdServerConnection]:
    """Every connection of the tenant, ordered by id, on *session*.

    With :func:`read_tenant_connections`, the only reads that enumerate a tenant's connections,
    for ``adapter_helpers`` alone (ruff ``TID251``): choosing among them is that module's job.
    """
    return list(
        session.scalars(
            select(AdServerConnection).filter_by(tenant_id=tenant_id).order_by(AdServerConnection.connection_id)
        )
    )


def read_tenant_connections(tenant_id: str) -> list[AdServerConnection]:
    """Every connection of the tenant, read in a fresh session and detached (see ``read_connections``)."""
    from src.core.database.database_session import get_db_session

    with get_db_session() as session:
        connections = list_tenant_connections(session, tenant_id)
        for connection in connections:
            session.expunge(connection)
        return connections
