"""Stored adapter ids are canonical: the migration lowercases them and resolves the "gam" alias.

Covers alembic revision fd7168df2175 (#2523). The integration suite builds its schema with
``Base.metadata.create_all``, so nothing else runs this revision's SQL, and the spellings it
rewrites are ones only data written under the previous registry holds.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.integration.migration_helpers import (
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    stored_column,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "fd7168df2175"
_PREVIOUS = "889f77e96cb7"
_TENANT = "mig_adapter_id_tenant"


@pytest.fixture
def at_previous(migration_db):
    """The database at the revision before this one, with one tenant."""
    return reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Migration Adapter Id",
        subdomain="mig-adapter-id",
    )


def _store(engine, adapter_id: str) -> None:
    """The tenant names *adapter_id* as its ad server, in both places an id is stored."""
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE tenants SET ad_server = :aid WHERE tenant_id = :tid"), {"aid": adapter_id, "tid": _TENANT}
        )
        conn.execute(
            text("INSERT INTO adapter_config (tenant_id, adapter_type) VALUES (:tid, :aid)"),
            {"aid": adapter_id, "tid": _TENANT},
        )


def _stored_ids(engine) -> tuple[str, str]:
    return (
        stored_column(engine, "adapter_config", "adapter_type", tenant_id=_TENANT),
        stored_column(engine, "tenants", "ad_server", tenant_id=_TENANT),
    )


@pytest.mark.parametrize(
    ("stored", "canonical"),
    [
        ("gam", "google_ad_manager"),
        ("GAM", "google_ad_manager"),
        ("Google_Ad_Manager", "google_ad_manager"),
        ("google_ad_manager", "google_ad_manager"),
        ("MOCK", "mock"),
        ("mock", "mock"),
        # An id no registered adapter serves keeps its name, lowercased: the factory refuses it.
        ("Kevel", "kevel"),
    ],
)
def test_upgrade_stores_each_adapter_id_in_its_canonical_spelling(at_previous, stored: str, canonical: str):
    engine, db_url = at_previous
    _store(engine, stored)

    run_alembic_upgrade(db_url, _REVISION)

    assert _stored_ids(engine) == (canonical, canonical)


def test_downgrade_keeps_the_canonical_ids(at_previous):
    engine, db_url = at_previous
    _store(engine, "gam")
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    assert _stored_ids(engine) == ("google_ad_manager", "google_ad_manager")
