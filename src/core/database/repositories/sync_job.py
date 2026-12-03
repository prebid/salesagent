"""Sync job repository: tenant-scoped access to the ``sync_jobs`` rows background work reports through."""

from __future__ import annotations

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from src.core.database.models import SyncJob
from src.core.database.repositories.base import Repository
from src.core.operator_errors import SyncJobNotFound


class SyncJobRepository(Repository):
    """Tenant-scoped access to sync jobs (inventory syncs, order approvals).

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = SyncJobNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def get(self, sync_id: str) -> SyncJob | None:
        """The job *sync_id* of this tenant, or ``None``."""
        return self._session.scalars(select(SyncJob).filter_by(tenant_id=self._tenant_id, sync_id=sync_id)).first()

    def latest(self, sync_type: str) -> SyncJob | None:
        """This tenant's most recently started job of *sync_type*, whatever its status, or ``None``."""
        return self._session.scalars(self._of_type(sync_type).order_by(SyncJob.started_at.desc()).limit(1)).first()

    def latest_completed(self, sync_type: str) -> SyncJob | None:
        """This tenant's most recently completed job of *sync_type*, or ``None``.

        Newest by when a job completed, not by when it started: of two jobs that overlap, the
        one that finished last wrote last. A completed job that records no completion time
        comes after every one that does.
        """
        stmt = self._of_type(sync_type, status="completed")
        return self._session.scalars(stmt.order_by(SyncJob.completed_at.desc().nulls_last()).limit(1)).first()

    def _of_type(self, sync_type: str, *, status: str | None = None) -> Select[tuple[SyncJob]]:
        """This tenant's jobs of *sync_type*, unordered; *status* narrows them to the jobs in that status."""
        stmt = select(SyncJob).where(SyncJob.tenant_id == self._tenant_id, SyncJob.sync_type == sync_type)
        return stmt if status is None else stmt.where(SyncJob.status == status)

    def record_failure(self, sync_id: str, operator_message: str) -> SyncJob | None:
        """Mark the job *sync_id* failed with *operator_message* (:meth:`SyncJob.mark_failed`); ``None`` if there is none."""
        job = self.get(sync_id)
        if job is not None:
            job.mark_failed(operator_message)
        return job
