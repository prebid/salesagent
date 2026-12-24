"""Sync job repository: tenant-scoped writes to the ``sync_jobs`` rows background work reports through.

It also holds the rule that tells a running job whose process stopped from one that is still
reporting: :func:`is_stale`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import SyncJob
from src.core.database.repositories.base import Repository
from src.core.operator_errors import SyncJobNotFound

#: A running job that has written no progress for this long is taken for one whose process
#: stopped. The background inventory sync writes its progress before each GAM fetch and before
#: each database write of one inventory type, so the longest gap between two writes is one
#: fetch or one write. Nothing measures that gap. One hour is the limit the rule this replaces
#: already used, and a limit that is too short fails a job that is alive.
STALE_AFTER = timedelta(hours=1)

#: The sync types whose running jobs :meth:`SyncJobRepository.fail_stale` fails. An
#: ``order_approval`` job is not one: failing it also has to notify the buyer and check the ad
#: server (#1658).
SWEPT_SYNC_TYPES: tuple[str, ...] = ("inventory", "orders")

#: What a job failed as stale stores for the operator. Its hour is :data:`STALE_AFTER`.
STALE_SYNC_MESSAGE = "Sync thread died (stale after 1+ hour with no progress) - marked as failed to allow fresh sync"

#: The key of ``SyncJob.progress`` that holds the time of the write. Only this module names it.
_PROGRESS_WRITTEN_AT = "updated_at"


def stamp_progress(progress: dict[str, Any], *, at: datetime | None = None) -> dict[str, Any]:
    """*progress* with the time of this write (*at*, or now), as a job stores it."""
    return {**progress, _PROGRESS_WRITTEN_AT: (at or datetime.now(UTC)).isoformat()}


def last_heard_from(job: SyncJob) -> datetime:
    """When *job* last wrote its progress, or when it started if no write stored a time that can be read."""
    written = (job.progress or {}).get(_PROGRESS_WRITTEN_AT)
    try:
        heard = datetime.fromisoformat(written) if isinstance(written, str) else job.started_at
    except ValueError:
        heard = job.started_at
    return heard if heard.tzinfo is not None else heard.replace(tzinfo=UTC)


def is_stale(job: SyncJob, now: datetime) -> bool:
    """Whether *job* has written no progress for longer than :data:`STALE_AFTER`."""
    return now - last_heard_from(job) > STALE_AFTER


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

    def find_running(self, sync_type: str) -> SyncJob | None:
        """This tenant's running job of *sync_type*, or ``None``."""
        return self._session.scalars(
            select(SyncJob).filter_by(tenant_id=self._tenant_id, sync_type=sync_type, status="running")
        ).first()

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

    def _running(self, sync_types: Sequence[str]) -> Sequence[SyncJob]:
        """This tenant's running jobs of *sync_types*, most recently started first."""
        return self._session.scalars(
            select(SyncJob)
            .where(
                SyncJob.tenant_id == self._tenant_id,
                SyncJob.status == "running",
                SyncJob.sync_type.in_(sync_types),
            )
            .order_by(SyncJob.started_at.desc())
        ).all()

    def find_live_running(self, sync_type: str) -> SyncJob | None:
        """This tenant's most recently started running job of *sync_type* that is not stale (:func:`is_stale`), or ``None``.

        The job a page shows as in progress. It writes nothing: a stale job stays running until
        :meth:`fail_stale` fails it.
        """
        now = datetime.now(UTC)
        return next((job for job in self._running((sync_type,)) if not is_stale(job, now)), None)

    def fail_stale(self) -> list[SyncJob]:
        """Fail this tenant's running jobs of :data:`SWEPT_SYNC_TYPES` that are stale (:func:`is_stale`); returns them.

        The time test runs here and not in the query: the time of a job's last write is inside
        its ``progress`` JSON.
        """
        now = datetime.now(UTC)
        stale = [job for job in self._running(SWEPT_SYNC_TYPES) if is_stale(job, now)]
        for job in stale:
            job.mark_failed(STALE_SYNC_MESSAGE)
        return stale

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
