"""Read explicitly selected ad-server connections within a tenant."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import AdapterConfig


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

    def get_row(self, connection_id: str) -> AdapterConfig:
        """Read the selected connection on the caller's tenant-scoped session."""
        return self._session.scalars(
            select(AdapterConfig).where(
                AdapterConfig.tenant_id == self._tenant_id, AdapterConfig.connection_id == connection_id
            )
        ).one()
