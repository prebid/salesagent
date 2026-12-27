"""Recording that a sync job failed, for every place a job's work runs.

The GAM sync manager, the admin sync API, the background inventory sync and the order
approval poller each run a ``SyncJob``'s work and report its failure on the job, where
the admin UI's status routes read it. They all write it through
:func:`record_sync_failure`, in a unit of work of its own: a sync's own work by running
inside :func:`recording_job_failure`, and a standalone caller directly.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from src.core.database.models import SyncJob
from src.core.operator_errors import RecordedFailure, best_effort, safe_error_message

if TYPE_CHECKING:
    from src.core.database.repositories.sync_job import SyncJobRepository

#: A running job that has written no progress for this long is taken for one whose process
#: stopped. The background inventory sync writes its progress before each GAM fetch and before
#: each database write of one inventory type, so the longest gap between two writes is one
#: fetch or one write. Nothing measures that gap. One hour is the limit the rule this replaces
#: already used. A limit that is too short fails a job that is alive, and a second sync then
#: starts beside it. If one fetch or one write outgrows the limit, raise it as a stopgap; what
#: replaces it is a signal on the row that does not wait for a phase to end, a heartbeat or an
#: owner column, which belongs to the worker in #1069.
STALE_AFTER = timedelta(hours=1)

#: The sync types whose stopped jobs :func:`fail_stopped_jobs` fails. An ``order_approval`` job
#: is not one: failing it also has to notify the buyer and check the ad server (#1658).
SWEPT_SYNC_TYPES: tuple[str, ...] = ("inventory", "orders")

#: What a job failed as stopped stores for the operator, with the limit it was held to.
STALE_SYNC_MESSAGE = (
    f"Sync thread died (stale after {STALE_AFTER // timedelta(hours=1)}+ hour with no progress)"
    " - marked as failed to allow fresh sync"
)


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
    thread that suppresses it ends quietly. :func:`fail_stopped_jobs` fails the job left running.
    """
    try:
        yield
    except Exception as e:  # noqa: BLE001 - every failure of a sync is recorded on its job, then re-raised
        operator_message = e.operator_message if isinstance(e, SyncFailed) else safe_error_message(e, context)
        with best_effort(f"Recording sync {sync_id}'s failure failed"):
            record_sync_failure(tenant_id, sync_id, operator_message)
        raise SyncFailed(sync_id, operator_message) from e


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


def recorded_job_answer(tenant_id: str, sync_id: str) -> dict[str, Any]:
    """The job *sync_id* as a sync recorded it, read in a unit of work of its own: a trigger route's answer once the sync returns.

    Raises the job repository's ``NOT_FOUND`` when no such job is recorded for *tenant_id*.
    """
    from src.core.database.repositories.uow import SyncJobUoW

    with SyncJobUoW(tenant_id) as uow:
        assert uow.sync_jobs is not None
        return job_answer(uow.sync_jobs.require(uow.sync_jobs.get, sync_id))


def fail_stopped_jobs(sync_jobs: SyncJobRepository) -> list[SyncJob]:
    """Fail the tenant's running jobs of :data:`SWEPT_SYNC_TYPES` not heard from for :data:`STALE_AFTER`; returns them.

    Such a job was left running by a process that stopped. The test reads the job's row and
    the clock only, so every process that asks gets the same answer.
    """
    return sync_jobs.fail_stale(SWEPT_SYNC_TYPES, datetime.now(UTC) - STALE_AFTER, STALE_SYNC_MESSAGE)


def inventory_sync_in_progress(sync_jobs: SyncJobRepository) -> SyncJob | None:
    """The tenant's inventory sync that is running and was heard from within :data:`STALE_AFTER`, or ``None``.

    The one answer to "is an inventory sync in progress": the refusal of a new sync and the
    settings page both ask it, so the page never holds back a start the service would accept.
    """
    return sync_jobs.find_live_running("inventory", datetime.now(UTC) - STALE_AFTER)
