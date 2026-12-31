"""Integration test for the TIMESTAMPTZ migration (3a16c5fc27ce).

Verifies that the Alembic migration correctly converts naive TIMESTAMP columns
to TIMESTAMPTZ on upgrade, and reverts cleanly on downgrade, against a real
PostgreSQL instance.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from tests.integration.migration_helpers import run_alembic_downgrade, run_alembic_upgrade

# The migration under test
MIGRATION_REV = "3a16c5fc27ce"
PRE_MIGRATION_REV = "b0bde1dcb049"

# The legacy column stores a UTC wall time without an offset.
LEGACY_TIME = datetime(2025, 6, 15, 12, 30)

# Representative tables/columns to verify (subset of the full 73)
SPOT_CHECK_COLUMNS = [
    ("tenants", "created_at"),
    ("tenants", "updated_at"),
    ("media_buys", "start_time"),
    ("media_buys", "end_time"),
    ("media_buys", "created_at"),
    ("principals", "created_at"),
    ("audit_logs", "timestamp"),
    ("products", "expires_at"),
    ("creatives", "created_at"),
    ("sync_jobs", "started_at"),
]


def _get_column_type(engine, table_name, column_name):
    """Query information_schema for the actual PostgreSQL column type."""
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT data_type FROM information_schema.columns WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table_name, "column": column_name},
        )
        row = result.fetchone()
        return row[0] if row else None


def _insert_test_tenant(engine, test_time):
    """Insert a minimal tenant row for data preservation testing.

    The two tests in this module share one migration database, and either
    can run first. When the downgrade test runs first it seeds this tenant
    and the row survives its downgrade, so seeding must be idempotent or
    the upgrade test fails on the tenants primary key.
    """
    with engine.connect() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (tenant_id, name, subdomain, "
                "created_at, updated_at) "
                "VALUES (:tid, :name, :sub, :ts, :ts) "
                "ON CONFLICT (tenant_id) DO NOTHING"
            ),
            {
                "tid": "test_tz_tenant",
                "name": "TZ Test",
                "sub": "tz-test",
                "ts": test_time,
            },
        )
        conn.commit()


@pytest.mark.requires_db
class TestTimestamptzMigration:
    """Test the TIMESTAMPTZ migration upgrade and downgrade."""

    def test_upgrade_converts_timestamp_to_timestamptz(self, migration_db):
        """Upgrade should convert all TIMESTAMP columns to TIMESTAMPTZ."""
        engine, db_url = migration_db

        # Step 1: Migrate to the revision BEFORE our migration
        run_alembic_upgrade(db_url, PRE_MIGRATION_REV)

        # Verify columns are naive TIMESTAMP before our migration
        for table, column in SPOT_CHECK_COLUMNS:
            col_type = _get_column_type(engine, table, column)
            assert col_type == "timestamp without time zone", (
                f"{table}.{column} should be TIMESTAMP before migration, got: {col_type}"
            )

        # Step 2: Insert test data with a naive timestamp
        _insert_test_tenant(engine, LEGACY_TIME)

        # Step 3: Run our migration (upgrade)
        run_alembic_upgrade(db_url, MIGRATION_REV)

        # Step 4: Verify columns are now TIMESTAMPTZ
        for table, column in SPOT_CHECK_COLUMNS:
            col_type = _get_column_type(engine, table, column)
            assert col_type == "timestamp with time zone", (
                f"{table}.{column} should be TIMESTAMPTZ after upgrade, got: {col_type}"
            )

        # Exercise a non-UTC read even on UTC CI runners. Aware datetime equality
        # compares the instant regardless of the offset PostgreSQL returns.
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
            created_at = conn.execute(
                text("SELECT created_at FROM tenants WHERE tenant_id = 'test_tz_tenant'")
            ).scalar_one()
            assert created_at == LEGACY_TIME.replace(tzinfo=UTC)

    def test_downgrade_reverts_timestamptz_to_timestamp(self, migration_db):
        """Downgrade should revert TIMESTAMPTZ columns back to TIMESTAMP."""
        engine, db_url = migration_db

        # Normally the database is already at MIGRATION_REV, with test data, from the
        # previous test in this module (they share the module-scoped migration_db).
        # The integration tox env runs xdist with --dist loadfile so this whole file
        # stays on one worker in order. Self-contained fallback (#1572 fallout): under
        # xdist --dist load this test can land on a different worker than the upgrade
        # test — a fresh, empty DB. Detect that and replay the upgrade test's setup
        # instead of assuming its state.
        col_type = _get_column_type(engine, "tenants", "created_at")
        if col_type is None:
            run_alembic_upgrade(db_url, PRE_MIGRATION_REV)
            _insert_test_tenant(engine, LEGACY_TIME)
            run_alembic_upgrade(db_url, MIGRATION_REV)
            col_type = _get_column_type(engine, "tenants", "created_at")
        assert col_type == "timestamp with time zone", f"Expected TIMESTAMPTZ before downgrade, got: {col_type}"

        # Seed the survival-check row if the sibling test didn't (fresh worker).
        with engine.connect() as conn:
            existing = conn.execute(text("SELECT 1 FROM tenants WHERE tenant_id = 'test_tz_tenant'")).fetchone()
        if existing is None:
            _insert_test_tenant(engine, LEGACY_TIME.replace(tzinfo=UTC))

        # The downgrade casts to TIMESTAMP in the session time zone. Alembic
        # opens its own connection, so use UTC there to restore the legacy value.
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("PGTZ", "UTC")
            run_alembic_downgrade(db_url, PRE_MIGRATION_REV)

        # Step 2: Verify columns are back to TIMESTAMP
        for table, column in SPOT_CHECK_COLUMNS:
            col_type = _get_column_type(engine, table, column)
            assert col_type == "timestamp without time zone", (
                f"{table}.{column} should be TIMESTAMP after downgrade, got: {col_type}"
            )

        # Step 3: Verify data survives the roundtrip
        with engine.connect() as conn:
            created_at = conn.execute(
                text("SELECT created_at FROM tenants WHERE tenant_id = 'test_tz_tenant'")
            ).scalar_one()
            assert created_at == LEGACY_TIME
