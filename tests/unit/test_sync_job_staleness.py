"""The rule that tells a running sync job that stopped from one that is still reporting."""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.repositories.sync_job import STALE_AFTER, is_stale, last_heard_from, stamp_progress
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
    "progress", [None, {}, {"phase": "Starting"}], ids=["none", "empty", "written before the time was stored"]
)
def test_a_job_with_no_timed_progress_write_is_last_heard_from_at_its_start(progress):
    assert last_heard_from(SyncJobFactory.build(started_at=STARTED, progress=progress)) == STARTED


@pytest.mark.parametrize("stored", ["yesterday", 1767267000, None], ids=["not a time", "a number", "null"])
def test_a_stored_time_that_cannot_be_read_falls_back_to_the_start(stored):
    readable = stamp_progress({"phase": "x"}, at=REPORTED)
    unreadable = {key: (value if key == "phase" else stored) for key, value in readable.items()}
    assert last_heard_from(SyncJobFactory.build(started_at=STARTED, progress=unreadable)) == STARTED


def test_a_start_with_no_time_zone_is_read_as_utc():
    job = SyncJobFactory.build(started_at=STARTED.replace(tzinfo=None), progress=None)
    assert last_heard_from(job) == STARTED


@pytest.mark.parametrize(
    ("quiet_for", "stale"),
    [(STALE_AFTER, False), (STALE_AFTER + timedelta(seconds=1), True)],
    ids=["at the limit", "past the limit"],
)
def test_a_job_is_stale_only_past_the_limit(quiet_for, stale):
    job = SyncJobFactory.build(started_at=STARTED, progress=stamp_progress({"phase": "x"}, at=REPORTED))
    assert is_stale(job, REPORTED + quiet_for) is stale
