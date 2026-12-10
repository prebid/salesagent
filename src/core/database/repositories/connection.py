"""Tenant-scoped connection snapshots; registry/config policy belongs to the injected decoder."""

from collections.abc import Callable, Collection, Mapping
from copy import deepcopy

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from src.core.adapter_types import AdServerConnection, ConnectionConfig
from src.core.database.models import AdapterConfig

ConnectionConfigDecoder = Callable[[str, Mapping[str, object], Mapping[str, object]], tuple[str, ConnectionConfig]]


class ConnectionRepository:
    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def configured_adapters(self) -> dict[str, str]:
        """Connection IDs and registry keys, without loading credentials or vendor config."""
        query = select(AdapterConfig.connection_id, AdapterConfig.adapter_type).where(
            AdapterConfig.tenant_id == self._tenant_id
        )
        return dict(self._session.execute(query).tuples().all())

    def requires_review(self, connection_ids: Collection[str], operation: str) -> bool:
        """Seller review policy for the selected connections and operation."""
        rows = self._session.execute(
            select(AdapterConfig.config_json).where(
                AdapterConfig.tenant_id == self._tenant_id,
                AdapterConfig.connection_id.in_(connection_ids),
                AdapterConfig.requires_booking_review.is_(True),
            )
        )
        return any(operation in (config or {}).get("manual_approval_operations", [operation]) for (config,) in rows)

    def get_row(self, connection_id: str) -> AdapterConfig:
        """Read the selected connection on the caller's tenant-scoped session."""
        return self._session.scalars(
            select(AdapterConfig).where(
                AdapterConfig.tenant_id == self._tenant_id, AdapterConfig.connection_id == connection_id
            )
        ).one()

    def is_only_connection(self, connection_id: str) -> bool:
        """Whether a legacy unscoped creative identifier can belong to this connection alone."""
        ids = self._session.scalars(
            select(AdapterConfig.connection_id).where(AdapterConfig.tenant_id == self._tenant_id).limit(2)
        ).all()
        return list(ids) == [connection_id]

    def get_snapshot(self, connection_id: str, *, decode_config: ConnectionConfigDecoder) -> AdServerConnection:
        """Decode the requested stored row on the caller's session, without invoking credential getters."""
        row = self.get_row(connection_id)
        values = deepcopy(
            {
                attribute.columns[0].name: getattr(row, attribute.key)
                for attribute in inspect(AdapterConfig).column_attrs
            }
        )
        key, config = decode_config(values["adapter_type"], values.pop("config_json"), values)
        return AdServerConnection(
            connection_id=row.connection_id, tenant_id=self._tenant_id, adapter_key=key, config=config
        )
