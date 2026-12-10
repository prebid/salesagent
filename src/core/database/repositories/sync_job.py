"""Sync job repository: tenant-scoped writes to the ``sync_jobs`` rows background work reports through."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import AdapterConfig, MediaBuyPlacement, SyncJob
from src.core.database.repositories.base import Repository
from src.core.database.repositories.effects import SessionEffectsMixin
from src.core.operator_errors import SyncJobNotFound


class SyncJobRepository(SessionEffectsMixin, Repository):
    """Tenant-scoped access to sync jobs (inventory syncs, order approvals).

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = SyncJobNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    def create(
        self,
        sync_id: str,
        sync_type: str,
        *,
        adapter_type: str,
        status: str,
        triggered_by: str,
        triggered_by_id: str,
        progress: dict[str, Any] | None = None,
    ) -> SyncJob:
        """Add the job *sync_id* of this tenant, started now, in *status*."""
        job = SyncJob(
            sync_id=sync_id,
            tenant_id=self._tenant_id,
            adapter_type=adapter_type,
            sync_type=sync_type,
            status=status,
            started_at=datetime.now(UTC),
            triggered_by=triggered_by,
            triggered_by_id=triggered_by_id,
            progress=progress,
        )
        self._session.add(job)
        return job

    def get(self, sync_id: str) -> SyncJob | None:
        """The job *sync_id* of this tenant, or ``None``."""
        return self._session.scalars(select(SyncJob).filter_by(tenant_id=self._tenant_id, sync_id=sync_id)).first()

    def activation_connection(
        self, media_buy_id: str, order_id: str, connection_id: str | None
    ) -> tuple[str, str] | None:
        """Identify the connection that owns a booked order on this seller buy."""
        stmt = (
            select(AdapterConfig.connection_id, AdapterConfig.adapter_type)
            .select_from(MediaBuyPlacement)
            .join(MediaBuyPlacement.connection)
            .where(
                MediaBuyPlacement.tenant_id == self._tenant_id,
                MediaBuyPlacement.media_buy_id == media_buy_id,
                MediaBuyPlacement.order_id == order_id,
            )
        )
        if connection_id is not None:
            stmt = stmt.where(MediaBuyPlacement.connection_id == connection_id)
        # Serialize starts for this external order until its job row is committed.
        row = self._session.execute(stmt.with_for_update(of=MediaBuyPlacement)).one_or_none()
        return (row.connection_id, row.adapter_type) if row is not None else None

    def find_running(
        self, sync_type: str, *, order_id: str | None = None, connection_id: str | None = None
    ) -> SyncJob | None:
        """This tenant's running job of *sync_type*, or ``None``."""
        stmt = select(SyncJob).filter_by(tenant_id=self._tenant_id, sync_type=sync_type, status="running")
        if order_id is not None:
            stmt = stmt.where(SyncJob.progress["order_id"].as_string() == order_id)
        if connection_id is not None:
            recorded_owner = SyncJob.progress["connection_id"].as_string()
            # Jobs written before connection routing carry only the tenant and order ID.
            stmt = stmt.where((recorded_owner == connection_id) | recorded_owner.is_(None))
        return self._session.scalars(stmt).first()

    def find_recent(self, sync_type: str, since: datetime) -> SyncJob | None:
        """A job of *sync_type* started at or after *since* that is running or completed, or ``None``."""
        return self._session.scalars(
            select(SyncJob).where(
                SyncJob.tenant_id == self._tenant_id,
                SyncJob.sync_type == sync_type,
                SyncJob.status.in_(["running", "completed"]),
                SyncJob.started_at >= since,
            )
        ).first()

    def mark_running(self, sync_id: str) -> SyncJob | None:
        """Mark the job *sync_id* running; ``None`` if there is none."""
        job = self.get(sync_id)
        if job is not None:
            job.status = "running"
        return job

    def mark_completed(self, sync_id: str, summary: dict[str, Any] | None) -> SyncJob | None:
        """Mark the job *sync_id* completed now, with *summary*; ``None`` if there is none."""
        job = self.get(sync_id)
        if job is not None:
            job.status = "completed"
            job.completed_at = datetime.now(UTC)
            job.summary = json.dumps(summary) if summary is not None else None
        return job

    def record_failure(self, sync_id: str, operator_message: str) -> SyncJob | None:
        """Mark the job *sync_id* failed with *operator_message* (:meth:`SyncJob.mark_failed`); ``None`` if there is none."""
        job = self.get(sync_id)
        if job is not None:
            job.mark_failed(operator_message)
        return job
