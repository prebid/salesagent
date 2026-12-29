"""Sync job repository: tenant-scoped writes to the ``sync_jobs`` rows background work reports through.

A job's ``progress`` stores the time of its last write (:func:`stamp_progress`), and
:func:`last_heard_from` reads it. What that time decides is policy: ``src/services/sync_jobs.py``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import SyncJob
from src.core.database.repositories.base import Repository
from src.core.operator_errors import SyncJobNotFound

#: The key of ``SyncJob.progress`` that holds the time of the write. Only this module names it.
_PROGRESS_WRITTEN_AT = "updated_at"


def stamp_progress(progress: dict[str, Any], *, at: datetime | None = None) -> dict[str, Any]:
    """*progress* with the time of this write (*at*, or now), as a job stores it."""
    return {**progress, _PROGRESS_WRITTEN_AT: (at or datetime.now(UTC)).isoformat()}


def last_heard_from(job: SyncJob) -> datetime:
    """When *job* last wrote its progress, or when it started if no write has stored a time."""
    written = (job.progress or {}).get(_PROGRESS_WRITTEN_AT)
    return datetime.fromisoformat(written) if written else job.started_at


def heard_from_since(job: SyncJob, since: datetime) -> bool:
    """Whether *job* started, or last wrote its progress, at or after *since*."""
    return last_heard_from(job) >= since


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

    def create_order_approval(
        self, order_id: str, *, adapter_type: str, triggered_by_id: str, progress: dict[str, Any]
    ) -> SyncJob:
        """Add a running ``order_approval`` job of this tenant for the ad server's order *order_id*.

        The repository names the job: an id built from the order id and the time collided across
        tenants that share an order number, and ``sync_id`` alone is the table's key.
        """
        return self.create(
            f"approval_{uuid4().hex}",
            "order_approval",
            adapter_type=adapter_type,
            status="running",
            triggered_by="order_creation",
            triggered_by_id=triggered_by_id,
            progress=stamp_progress({**progress, "order_id": order_id}),
        )

    def find_running_order_approval(self, order_id: str) -> SyncJob | None:
        """This tenant's running ``order_approval`` job for the ad server's order *order_id*, or ``None``.

        Not a claim: two starts in different transactions can both find none. The only caller
        starts one approval for an order it has just booked (``approve_on_booking``).
        """
        return next(
            (job for job in self._running(("order_approval",)) if (job.progress or {}).get("order_id") == order_id),
            None,
        )

    def write_progress(self, sync_id: str, changes: dict[str, Any]) -> SyncJob | None:
        """Merge *changes* into the job *sync_id*'s progress, stamped with the time; ``None`` if there is none.

        The merged progress is a new value: ``progress`` is a JSON column without mutation
        tracking, so a change made to the stored dict in place is never written.
        """
        job = self.get(sync_id)
        if job is not None:
            job.progress = stamp_progress({**(job.progress or {}), **changes})
        return job

    def get(self, sync_id: str) -> SyncJob | None:
        """The job *sync_id* of this tenant, or ``None``."""
        return self._session.scalars(select(SyncJob).filter_by(tenant_id=self._tenant_id, sync_id=sync_id)).first()

    def find_running(self, sync_type: str) -> SyncJob | None:
        """This tenant's most recently started running job of *sync_type*, or ``None``."""
        return next(iter(self._running((sync_type,))), None)

    def last_completed(self, sync_type: str | None = None) -> SyncJob | None:
        """This tenant's most recently completed job of *sync_type* (``None``: of any type), or ``None``.

        By completion time, a job recorded with none last, so it never hides one that has one.
        """
        stmt = select(SyncJob).where(SyncJob.tenant_id == self._tenant_id, SyncJob.status == "completed")
        if sync_type is not None:
            stmt = stmt.where(SyncJob.sync_type == sync_type)
        return self._session.scalars(stmt.order_by(SyncJob.completed_at.desc().nulls_last()).limit(1)).first()

    def find_recent(self, sync_type: str | None, since: datetime) -> SyncJob | None:
        """A job of *sync_type* (``None``: of any type) started at or after *since* that is running or completed, or ``None``."""
        stmt = select(SyncJob).where(
            SyncJob.tenant_id == self._tenant_id,
            SyncJob.status.in_(["running", "completed"]),
            SyncJob.started_at >= since,
        )
        if sync_type is not None:
            stmt = stmt.where(SyncJob.sync_type == sync_type)
        return self._session.scalars(stmt).first()

    def latest(self) -> SyncJob | None:
        """This tenant's most recently started job of any type and status, or ``None``."""
        return self._session.scalars(
            select(SyncJob).where(SyncJob.tenant_id == self._tenant_id).order_by(SyncJob.started_at.desc()).limit(1)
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

    def find_live_running(self, sync_type: str, heard_since: datetime) -> SyncJob | None:
        """This tenant's most recently started running job of *sync_type* heard from since *heard_since*, or ``None``.

        It writes nothing: a job not heard from since then (:func:`heard_from_since`) stays
        running until :meth:`fail_stale` fails it.
        """
        return next((job for job in self._running((sync_type,)) if heard_from_since(job, heard_since)), None)

    def fail_stale(self, sync_types: Sequence[str], heard_since: datetime, operator_message: str) -> list[SyncJob]:
        """Fail, with *operator_message*, this tenant's running jobs of *sync_types* not heard from since *heard_since*.

        Returns the jobs it failed. The time test runs here and not in the query: the time of
        a job's last write is inside its ``progress`` JSON.
        """
        stale = [job for job in self._running(sync_types) if not heard_from_since(job, heard_since)]
        for job in stale:
            job.mark_failed(operator_message)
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
