"""Revision 5b1e7c2d9a40 writes an adapter_config record for each tenant that names its ad server only in the column.

The adapter factory reads only the ``adapter_config`` record (#2523), so a tenant the super-admin
``create_tenant`` page made, with ``tenants.ad_server`` set and no record, would lose its ad
server. The revision writes the record the column describes (owner ruling 2026-12-13). This module
is the revision's only grading: the integration suite builds its schema with
``Base.metadata.create_all``, so nothing else executes a migration's SQL.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.integration.migration_helpers import reset_to_revision, run_alembic_downgrade, run_alembic_upgrade

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "5b1e7c2d9a40"
_PREVIOUS = "5c2e8a1f9b47"


@pytest.fixture
def at_previous(migration_db):
    """The database at the revision before this one, with tenants in each state the backfill reads.

    ``reset_to_revision`` seeds ``t_column_only`` with ``ad_server = 'mock'`` and no record.
    """
    engine, db_url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id="t_column_only",
        tenant_name="Column only",
        subdomain="mig-column-only",
    )
    with engine.begin() as conn:
        for tenant_id, ad_server in (
            ("t_gam_column", "google_ad_manager"),
            ("t_with_record", "mock"),
            ("t_none", None),
        ):
            conn.execute(
                text(
                    "INSERT INTO tenants (tenant_id, name, subdomain, virtual_host, virtual_host_name, ad_server, is_active) "
                    "VALUES (:tid, :tid, :tid, :host, :host, :ad_server, true)"
                ),
                {"tid": tenant_id, "host": f"{tenant_id.replace('_', '-')}.example.com", "ad_server": ad_server},
            )
        # A record that disagrees with the column: the record has always won.
        conn.execute(text("INSERT INTO adapter_config (tenant_id, adapter_type) VALUES ('t_with_record', 'kevel')"))
    return engine, db_url


def _records(engine) -> dict[str, str]:
    with engine.connect() as conn:
        return {
            row[0]: row[1] for row in conn.execute(text("SELECT tenant_id, adapter_type FROM adapter_config")).all()
        }


def _columns(engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        return {row[0]: row[1] for row in conn.execute(text("SELECT tenant_id, ad_server FROM tenants")).all()}


def test_the_upgrade_writes_the_record_the_column_describes(at_previous):
    engine, db_url = at_previous
    assert _records(engine) == {"t_with_record": "kevel"}, "the seed is not in the state the backfill corrects"

    run_alembic_upgrade(db_url, _REVISION)

    assert _records(engine) == {
        "t_column_only": "mock",
        "t_gam_column": "google_ad_manager",
        "t_with_record": "kevel",
    }


def test_the_upgrade_writes_a_column_only_tenant_that_needs_no_manual_approval(at_previous):
    """The #1976 decision: a tenant with ``ad_server = 'mock'`` and no record approves without review.

    On main, ``mock.Adapter`` read a missing ``manual_approval_required`` as false, so the record
    the backfill writes carries false for every approval flag and buyers see no change.
    """
    engine, db_url = at_previous
    run_alembic_upgrade(db_url, _REVISION)

    with engine.connect() as conn:
        flags = conn.execute(
            text(
                "SELECT gam_manual_approval_required, kevel_manual_approval_required, mock_manual_approval_required "
                "FROM adapter_config WHERE tenant_id = 't_column_only'"
            )
        ).one()
    assert tuple(flags) == (False, False, False)


def test_the_upgrade_leaves_no_tenant_whose_column_names_an_ad_server_without_a_record(at_previous):
    engine, db_url = at_previous
    run_alembic_upgrade(db_url, _REVISION)

    with engine.connect() as conn:
        orphans = conn.execute(
            text(
                "SELECT t.tenant_id FROM tenants t WHERE t.ad_server IS NOT NULL AND t.ad_server <> '' "
                "AND NOT EXISTS (SELECT 1 FROM adapter_config a WHERE a.tenant_id = t.tenant_id)"
            )
        ).all()
    assert orphans == []


def test_the_downgrade_writes_the_column_from_the_record_where_it_is_empty(at_previous):
    engine, db_url = at_previous
    run_alembic_upgrade(db_url, _REVISION)
    with engine.begin() as conn:
        # A tenant created after the upgrade: a record and no column, as create_tenant now writes it.
        conn.execute(text("UPDATE tenants SET ad_server = NULL WHERE tenant_id = 't_gam_column'"))

    run_alembic_downgrade(db_url, _PREVIOUS)

    assert _columns(engine) == {
        "t_column_only": "mock",
        "t_gam_column": "google_ad_manager",
        "t_with_record": "mock",
        "t_none": None,
    }
