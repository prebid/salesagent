"""The health probes answer a failure with their own fixed body, and log it without a traceback.

``/health`` and ``/api/health`` went through the admin error handler while the database was
down. Every probe then logged a full traceback, and ``/api/health`` answered the handler's
``{"success": false, "error": ...}`` instead of its own ``{"status": "unhealthy"}``, which a
monitor that parses the body reads.

The outage is real: the settings name a PostgreSQL port nothing listens on, so the probe's
connection is refused. No test database is needed. ``/health/config`` had the same handler
answer for settings that do not validate, in place of its ``{"status": "unhealthy", ...}`` body.
"""

import logging

import pytest

from src.admin.app import create_app
from src.core.database.database_session import reset_engine, reset_health_state
from tests.helpers.settings_injection import inject_database

pytestmark = [pytest.mark.integration]


@pytest.fixture
def client_with_database_down(monkeypatch):
    # create_app() loads the settings afresh, so the outage is injected after it.
    app = create_app()
    app.config["TESTING"] = True
    inject_database(monkeypatch, database_url="postgresql://probe:probe@127.0.0.1:1/probe", database_connect_timeout=1)
    reset_engine()
    with app.test_client() as client:
        yield client
    # The probe marked the database unhealthy, and the engine points at the refused port.
    reset_engine()
    reset_health_state()


def _tracebacks(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.exc_info]


def test_health_answers_a_database_outage_with_its_fixed_text(client_with_database_down, caplog):
    with caplog.at_level(logging.INFO):
        response = client_with_database_down.get("/health")

    assert (response.status_code, response.get_data(as_text=True)) == (500, "Database connection failed")
    assert _tracebacks(caplog) == []


def test_api_health_answers_a_database_outage_with_its_unhealthy_body(client_with_database_down, caplog):
    with caplog.at_level(logging.INFO):
        response = client_with_database_down.get("/api/health")

    assert (response.status_code, response.get_json()) == (500, {"status": "unhealthy"})
    assert _tracebacks(caplog) == []


def test_a_probe_inside_the_fail_fast_window_does_not_extend_it(client_with_database_down):
    """A refused probe marks the database unhealthy once; later probes in the window answer without resetting it."""
    from src.core.database import database_session

    client_with_database_down.get("/health")
    failed_at = database_session._last_health_check

    response = client_with_database_down.get("/api/health")

    assert (response.status_code, response.get_json()) == (500, {"status": "unhealthy"})
    assert database_session._last_health_check == failed_at


def test_config_health_answers_settings_that_do_not_validate_with_its_unhealthy_body(monkeypatch, caplog):
    """``/health/config`` re-reads the environment; a value that does not validate is its own fixed answer."""
    app = create_app()
    app.config["TESTING"] = True
    monkeypatch.setenv("DB_POOL_SIZE", "not-a-number")

    with caplog.at_level(logging.INFO), app.test_client() as client:
        response = client.get("/health/config")

    assert (response.status_code, response.get_json()) == (
        500,
        {
            "status": "unhealthy",
            "service": "admin-ui",
            "component": "configuration",
            "error": "Configuration validation failed; the server log has the details",
        },
    )
    assert _tracebacks(caplog) == []
