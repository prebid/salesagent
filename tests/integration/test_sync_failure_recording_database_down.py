"""A sync that fails because the database is down still ends with its own ``SyncFailed``.

Recording the failure on the job needs the database too, so it fails as well.
``recording_job_failure`` let that second error escape in place of ``SyncFailed``. The
background inventory sync thread suppresses only ``SyncFailed``, so the recording error
reached ``threading.excepthook``. The recording is now best effort: its failure is logged,
and ``SyncFailed`` is raised as before. Stale-job detection clears the job left running.

The outage is real: the settings name a PostgreSQL port nothing listens on, so no test
database is needed.
"""

import logging

import pytest
from sqlalchemy.exc import OperationalError

from src.core.database.database_session import reset_engine, reset_health_state
from src.services.sync_jobs import SyncFailed, recording_job_failure
from tests.helpers.settings_injection import inject_database

pytestmark = [pytest.mark.integration]


@pytest.fixture
def database_down(monkeypatch):
    inject_database(monkeypatch, database_url="postgresql://probe:probe@127.0.0.1:1/probe", database_connect_timeout=1)
    reset_engine()
    yield
    reset_engine()
    reset_health_state()


def test_a_failure_the_database_cannot_record_still_raises_sync_failed(database_down, caplog):
    cause = OperationalError("SELECT 1", {}, Exception("connection refused"))

    with caplog.at_level(logging.ERROR), pytest.raises(SyncFailed) as raised:
        with recording_job_failure("t-sync", "sync_1", "Inventory sync sync_1 failed"):
            raise cause

    assert raised.value.__cause__ is cause
    assert raised.value.sync_id == "sync_1"
    assert "Recording sync sync_1's failure failed" in caplog.text
