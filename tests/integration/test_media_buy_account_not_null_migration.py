"""Every media buy is on an account: the migration makes media_buys.account_id NOT NULL.

Covers alembic revision 889f77e96cb7 (#2523). The integration suite builds its schema with
``Base.metadata.create_all``, so nothing else runs this revision's SQL, and the abort branch
fires only against a database that holds a buy with no account, which nothing else produces.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.integration.migration_helpers import (
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    seed_account,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "889f77e96cb7"
_PREVIOUS = "3cbc20ff3d72"
_TENANT = "mig_mb_account_tenant"
_PRINCIPAL = "mig_mb_account_principal"
_ACCOUNT = "mig_mb_account"


@pytest.fixture
def at_previous(migration_db):
    """The database at the revision before this one, with one tenant, its principal and an account."""
    engine, db_url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Migration MB Account",
        subdomain="mig-mb-account",
    )
    seed_account(engine, tenant_id=_TENANT, account_id=_ACCOUNT, domain=None, operator=None)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, token_prefix) "
                "VALUES (:tid, :pid, 'Migration Principal', '{}'::jsonb, :hash, 'mig')"
            ),
            {"tid": _TENANT, "pid": _PRINCIPAL, "hash": "0" * 64},
        )
    return engine, db_url


def _seed_buy(engine, media_buy_id: str, account_id: str | None) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO media_buys (media_buy_id, tenant_id, principal_id, order_name, advertiser_name, "
                "start_date, end_date, status, raw_request, account_id) "
                "VALUES (:mbid, :tid, :pid, 'Order', 'Advertiser', DATE '2026-01-10', DATE '2026-01-20', "
                "'active', '{}'::jsonb, :aid)"
            ),
            {"mbid": media_buy_id, "tid": _TENANT, "pid": _PRINCIPAL, "aid": account_id},
        )


def _account_id_is_nullable(engine) -> bool:
    with engine.connect() as conn:
        column = next(c for c in inspect(conn).get_columns("media_buys") if c["name"] == "account_id")
    return bool(column["nullable"])


def _account_fk_on_delete(engine) -> str | None:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT confdeltype FROM pg_constraint WHERE conname = 'fk_media_buys_account' "
                "AND conrelid = 'media_buys'::regclass"
            )
        ).scalar()


def test_upgrade_makes_the_account_required_and_keeps_the_buys(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_on_account", _ACCOUNT)

    run_alembic_upgrade(db_url, _REVISION)

    assert _account_id_is_nullable(engine) is False
    # 'a' is NO ACTION: deleting an account a buy is on is refused, where it used to null the buy's.
    assert _account_fk_on_delete(engine) == "a"
    with engine.connect() as conn:
        stored = conn.execute(text("SELECT account_id FROM media_buys WHERE media_buy_id = 'mb_on_account'")).scalar()
    assert stored == _ACCOUNT
    with pytest.raises(IntegrityError):
        _seed_buy(engine, "mb_without_account", None)


def test_downgrade_makes_the_account_optional_again(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_on_account", _ACCOUNT)
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    assert _account_id_is_nullable(engine) is True
    # 'n' is SET NULL, as the revision before this one declared it.
    assert _account_fk_on_delete(engine) == "n"


def test_upgrade_aborts_on_a_buy_with_no_account_and_changes_nothing(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_on_account", _ACCOUNT)
    _seed_buy(engine, "mb_no_account_1", None)
    _seed_buy(engine, "mb_no_account_2", None)

    with pytest.raises(RuntimeError) as aborted:
        run_alembic_upgrade(db_url, _REVISION)

    assert str(aborted.value) == "2 media buys have no account_id; assign each an account"
    assert _account_id_is_nullable(engine) is True
    with engine.connect() as conn:
        unassigned = conn.execute(text("SELECT count(*) FROM media_buys WHERE account_id IS NULL")).scalar()
    assert unassigned == 2, "the upgrade must not assign an account itself"
