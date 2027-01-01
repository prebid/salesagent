"""Revision 8238721bd686 converts every stored AI review policy to one key set, and refuses to guess.

``tenants.ai_policy`` is ``JSONType(model=AIReviewPolicy)`` from this revision on (GH #2603).
The settings form stored the policy under keys the AI reviewer never read, so the rows
stored before it hold the form's keys, and the model (no defaults, no undeclared keys) loads
none of them. The revision rewrites each row to the model's four keys and drops the two
threshold columns that only the settings page read. This module is the revision's only
grading: the integration suite builds its schema with ``Base.metadata.create_all``, so
nothing else executes a migration's SQL.

The assertion that matters is that a converted row loads through the ORM: ``JSONType``
validates on read, so a row the revision left in the form's shape raises there.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from src.core.database.models import Tenant
from src.core.schemas.ai_review_policy import AIReviewPolicy
from tests.integration.migration_helpers import (
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    stored_column,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "8238721bd686"
_PREVIOUS = "5c2e8a1f9b47"
_TENANT = "mig_aipol_tenant"
_SEEDED_TENANT = {"tenant_id": _TENANT, "tenant_name": "Migration AI review policy", "subdomain": "mig-aipol"}
#: The two columns the settings form wrote the thresholds to, which this revision drops.
_COLUMNS = {"creative_auto_approve_threshold", "creative_auto_reject_threshold"}
_DEFAULT_CATEGORIES = ["political", "healthcare", "financial"]


@pytest.fixture
def before_revision(migration_db):
    """The module-scoped database at the revision before this one, with one tenant and no policy."""
    return reset_to_revision(migration_db, revision=_PREVIOUS, **_SEEDED_TENANT)


def _store(engine, policy: Any) -> None:
    """Write the tenant's policy as raw JSONB, the way the schema before this revision held it."""
    document = None if policy is None else json.dumps(policy)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE tenants SET ai_policy = CAST(:document AS jsonb) WHERE tenant_id = :tid"),
            {"document": document, "tid": _TENANT},
        )


def _stored(engine) -> Any:
    return stored_column(engine, "tenants", "ai_policy", tenant_id=_TENANT)


def _load_through_orm(engine) -> AIReviewPolicy | None:
    with Session(engine) as session:
        tenant = session.get(Tenant, _TENANT)
        assert tenant is not None
        return tenant.ai_policy


def _threshold_columns(engine) -> set[str]:
    """Which of the two threshold columns ``tenants`` has."""
    with engine.begin() as conn:
        return {column["name"] for column in inspect(conn).get_columns("tenants")} & _COLUMNS


def _threshold_column_values(engine) -> tuple[float, float]:
    """What the two threshold columns hold for the tenant, approve then reject."""
    with engine.begin() as conn:
        approve, reject = conn.execute(
            text(
                "SELECT creative_auto_approve_threshold, creative_auto_reject_threshold "
                "FROM tenants WHERE tenant_id = :tid"
            ),
            {"tid": _TENANT},
        ).one()
    return (approve, reject)


def _policy(approve: float, reject: float, categories: list[str], learn: bool) -> dict[str, Any]:
    """A row as this revision stores it: the model's four keys."""
    return {
        "auto_approve_threshold": approve,
        "auto_reject_threshold": reject,
        "always_require_human_for": categories,
        "learn_from_overrides": learn,
    }


def _form(approve: Any, reject: Any, categories: str, learn: bool) -> dict[str, Any]:
    """A row as the settings form stored it before this revision."""
    return {
        "creative_auto_approve_threshold": approve,
        "creative_auto_reject_threshold": reject,
        "sensitive_categories": categories,
        "learn_from_overrides": learn,
    }


#: (stored before the revision, stored after it).
_CONVERSIONS = [
    # Any save of the Business Rules form that left the reject slider alone: the browser had
    # raised the column's 0.1 to the slider's minimum, so the form posted 0.5.
    pytest.param(
        _form(0.9, 0.5, "political, healthcare, financial", True),
        _policy(0.9, 0.9, _DEFAULT_CATEGORIES, True),
        id="the-settings-form-saved-untouched",
    ),
    pytest.param(
        _form(1.0, 0.75, " alcohol ,, gambling ", False),
        _policy(1.0, 0.75, ["alcohol", "gambling"], False),
        id="values-the-operator-chose",
    ),
    pytest.param(_form(0.9, 0.9, "", True), _policy(0.9, 0.9, [], True), id="a-cleared-category-field"),
    pytest.param(
        {"sensitive_categories": "alcohol", "learn_from_overrides": False},
        _policy(0.9, 0.9, ["alcohol"], False),
        id="a-post-that-carried-no-threshold",
    ),
    # Written by hand under the keys the reviewer read: these values took effect, 0.5 included.
    pytest.param(
        {"auto_approve_threshold": 0.6, "auto_reject_threshold": 0.5, "always_require_human_for": ["alcohol"]},
        _policy(0.6, 0.5, ["alcohol"], True),
        id="reviewer-keys-written-by-hand",
    ),
    pytest.param(
        _form(0.3, 0.1, "alcohol", True),
        _policy(0.9, 0.9, ["alcohol"], True),
        id="form-thresholds-the-sliders-cannot-show",
    ),
    pytest.param(
        _form(None, 0.95, "alcohol", True),
        _policy(0.9, 0.95, ["alcohol"], True),
        id="a-json-null-key-is-missing",
    ),
]

#: Rows the revision cannot read without guessing.
_BLOCKING = [
    pytest.param(["alcohol"], id="not-an-object"),
    pytest.param({"review_everything": True}, id="an-undeclared-key"),
    pytest.param({"creative_auto_approve_threshold": "high"}, id="a-threshold-that-is-not-a-number"),
    pytest.param({"always_require_human_for": "alcohol"}, id="categories-that-are-not-a-list"),
    pytest.param({"auto_approve_threshold": 0.3}, id="an-effective-threshold-the-model-cannot-hold"),
]


class TestTheUpgradeConvertsEveryRow:
    @pytest.mark.parametrize(("before", "after"), _CONVERSIONS)
    def test_a_stored_row_is_converted_and_loads(self, before_revision, before, after):
        engine, db_url = before_revision
        _store(engine, before)

        run_alembic_upgrade(db_url, _REVISION)

        assert _stored(engine) == after
        assert _load_through_orm(engine) == AIReviewPolicy(**after)

    def test_an_empty_object_becomes_null(self, before_revision):
        engine, db_url = before_revision
        _store(engine, {})

        run_alembic_upgrade(db_url, _REVISION)

        assert _stored(engine) is None
        assert _load_through_orm(engine) is None

    def test_a_tenant_that_saved_nothing_stays_null(self, before_revision):
        engine, db_url = before_revision
        _store(engine, None)

        run_alembic_upgrade(db_url, _REVISION)

        assert _stored(engine) is None
        assert _load_through_orm(engine) is None

    def test_the_two_threshold_columns_are_gone(self, before_revision):
        engine, db_url = before_revision
        assert _threshold_columns(engine) == _COLUMNS, "the revision before this one has both columns"

        run_alembic_upgrade(db_url, _REVISION)

        assert _threshold_columns(engine) == set()


class TestTheUpgradeRefusesToGuess:
    @pytest.mark.parametrize("policy", _BLOCKING)
    def test_a_row_it_cannot_read_stops_the_upgrade(self, before_revision, policy):
        engine, db_url = before_revision
        _store(engine, policy)

        with pytest.raises(RuntimeError) as excinfo:
            run_alembic_upgrade(db_url, _REVISION)

        message = str(excinfo.value)
        assert f"tenant={_TENANT}" in message, f"the abort must name the row: {message}"
        assert "1 stored AI review policy row(s)" in message, f"the headline must count the rows: {message}"
        assert _stored(engine) == policy, "an aborted upgrade must rewrite nothing"
        assert _threshold_columns(engine) == _COLUMNS, "an aborted upgrade must drop nothing"


class TestTheDowngradeRestoresTheFormsShape:
    def test_a_converted_row_returns_to_the_forms_keys_and_the_columns(self, before_revision):
        """The thresholds go back to both places the form wrote them, and the list back to a string."""
        engine, db_url = before_revision
        saved = _form(1.0, 0.75, "alcohol, gambling", False)
        _store(engine, saved)
        run_alembic_upgrade(db_url, _REVISION)

        run_alembic_downgrade(db_url, _PREVIOUS)

        assert _stored(engine) == saved
        assert _threshold_column_values(engine) == (1.0, 0.75)

    def test_a_tenant_that_saved_nothing_gets_the_column_defaults(self, before_revision):
        engine, db_url = before_revision
        _store(engine, None)
        run_alembic_upgrade(db_url, _REVISION)

        run_alembic_downgrade(db_url, _PREVIOUS)

        assert _stored(engine) is None
        assert _threshold_column_values(engine) == (0.9, 0.1)
