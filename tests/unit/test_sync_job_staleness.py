"""The time a sync job's progress stores, and the read that tells a job that stopped from one still reporting."""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.repositories.sync_job import heard_from_since, last_heard_from, stamp_progress
from src.services.sync_jobs import STALE_AFTER
from tests.factories import SyncJobFactory

STARTED = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
REPORTED = datetime(2026, 1, 1, 11, 30, tzinfo=UTC)


def test_stamp_progress_adds_one_key_and_leaves_the_callers_dict_alone():
    progress = {"phase": "Discovering Ad Units", "count": 7}
    stamped = stamp_progress(progress, at=REPORTED)
    assert {key: stamped[key] for key in progress} == progress
    assert len(stamped) == len(progress) + 1
    assert progress == {"phase": "Discovering Ad Units", "count": 7}


def test_a_job_is_last_heard_from_at_its_latest_progress_write():
    job = SyncJobFactory.build(started_at=STARTED, progress=stamp_progress({"phase": "x"}, at=REPORTED))
    assert last_heard_from(job) == REPORTED


@pytest.mark.parametrize(
    "progress", [None, {}, {"phase": "Starting"}], ids=["none", "empty", "not reported since it was created"]
)
def test_a_job_with_no_timed_progress_write_is_last_heard_from_at_its_start(progress):
    assert last_heard_from(SyncJobFactory.build(started_at=STARTED, progress=progress)) == STARTED


@pytest.mark.parametrize(
    ("quiet_for", "heard"),
    [(STALE_AFTER, True), (STALE_AFTER + timedelta(seconds=1), False)],
    ids=["at the limit", "past the limit"],
)
def test_a_job_counts_as_heard_from_until_it_is_quiet_for_longer_than_the_limit(quiet_for, heard):
    job = SyncJobFactory.build(started_at=STARTED, progress=stamp_progress({"phase": "x"}, at=REPORTED))
    now = REPORTED + quiet_for
    assert heard_from_since(job, now - STALE_AFTER) is heard
