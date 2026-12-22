"""Recording that a sync job failed, for every place a job's work runs.

The GAM sync manager, the admin sync API, the background inventory sync and the order
approval poller each run a ``SyncJob``'s work and report its failure on the job, where
the admin UI's status routes read it. They all write it through
:func:`record_sync_failure`, in a unit of work of its own: a sync's own work by running
inside :func:`recording_job_failure`, and a standalone caller directly.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.orm import Session

from src.core.database.models import SyncJob
from src.core.operator_errors import RecordedFailure, best_effort, safe_error_message


class SyncFailed(RecordedFailure):
    """A sync job failed and its failure is recorded; raised in place of the cause, which it chains.

    ``operator_message`` is the fixed text stored on the job, ending with the log reference
    the cause was logged under. A caller that records the same failure on another job, or
    answers it, reuses this text, so one failure keeps one log record and one reference.
    """

    def __init__(self, sync_id: str, operator_message: str):
        super().__init__(operator_message, f"Sync {sync_id} failed: {operator_message}")
        self.sync_id = sync_id

    def response_fields(self) -> dict[str, object]:
        return {"sync_id": self.sync_id, "status": "failed"}


def record_sync_failure(tenant_id: str, sync_id: str, operator_message: str) -> dict[str, Any]:
    """Mark the job *sync_id* failed with *operator_message*, in a unit of work of its own, for a caller that holds none.

    *operator_message* is fixed text (:meth:`SyncJob.mark_failed`). Returns the job's
    progress as it stood, for a caller that reports it on (the approval webhook); empty
    when the job has none or does not exist.
    """
    # Imported here: the GAM sync manager imports this module while the repositories
    # package is still importing the adapters (repositories.account -> core.helpers).
    from src.core.database.repositories.uow import SyncJobUoW

    with SyncJobUoW(tenant_id) as uow:
        assert uow.sync_jobs is not None
        job = uow.sync_jobs.record_failure(sync_id, operator_message)
        return dict(job.progress or {}) if job is not None else {}


@contextmanager
def recording_job_failure(tenant_id: str, sync_id: str, context: str) -> Iterator[None]:
    """Run a sync's work; if it raises, mark the job *sync_id* failed and raise :class:`SyncFailed`.

    The cause is logged once, by ``safe_error_message(cause, context)``, unless it is a
    nested sync's :class:`SyncFailed` (or a refusal raised as one), whose text the job
    takes over. The work writes the job's row only in units of work that close inside this
    block, never on a session held across it. A unit the work raised in has rolled back and
    closed on its way out, so its aborted transaction, and the lock it held on the job's
    row, are gone before :func:`record_sync_failure` writes the failure in a unit of its own.

    Recording is best effort: when the sync failed because the database is down, the write
    fails too. That is logged, and :class:`SyncFailed` is still raised, so a background
    thread that suppresses it ends quietly. Stale-job detection clears the job left running.
    """
    try:
        yield
    except Exception as e:  # noqa: BLE001 - every failure of a sync is recorded on its job, then re-raised
        operator_message = e.operator_message if isinstance(e, SyncFailed) else safe_error_message(e, context)
        with best_effort(f"Recording sync {sync_id}'s failure failed"):
            record_sync_failure(tenant_id, sync_id, operator_message)
        raise SyncFailed(sync_id, operator_message) from e


@contextmanager
def recording_failure(db_session: Session, sync_job: SyncJob, context: str) -> Iterator[None]:
    """Keep the session-based guard usable while callers migrate to sequential units.

    Capture the job's identity before the work can abort its session. On failure,
    release that transaction and its locks before the shared guard records the
    failure in its own unit. Successful work leaves the caller's session untouched;
    on failure the separate failure unit manages its own session lifecycle.
    """
    tenant_id, sync_id = sync_job.tenant_id, sync_job.sync_id
    try:
        yield
    except Exception:  # noqa: BLE001 - release the caller's aborted transaction before recording its failure
        db_session.rollback()
        with recording_job_failure(tenant_id, sync_id, context):
            raise
        raise


def job_answer(job: SyncJob) -> dict[str, Any]:
    """The sync job *job* as the sync routes answer it: the one shape every trigger, status and history route shares."""
    answer: dict[str, Any] = {
        "sync_id": job.sync_id,
        "tenant_id": job.tenant_id,
        "adapter_type": job.adapter_type,
        "sync_type": job.sync_type,
        "status": job.status,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "triggered_by": job.triggered_by,
        "triggered_by_id": job.triggered_by_id,
    }
    if job.completed_at:
        answer["completed_at"] = job.completed_at.isoformat()
        answer["duration_seconds"] = (job.completed_at - job.started_at).total_seconds()
    if job.summary:
        answer["summary"] = json.loads(job.summary)
    if job.error_message:
        answer["error"] = job.error_message
    return answer
