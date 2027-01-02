"""Every creative is bound to the account that synced it: revision 7c3d9e2a4b18 puts the account in its key.

The integration suite builds its schema with ``Base.metadata.create_all``, so nothing else runs
this revision's SQL, and its backfill and its refusal fire only against rows stored before it,
which nothing else produces (#2924).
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

_REVISION = "7c3d9e2a4b18"
_PREVIOUS = "3cbc20ff3d72"
_TENANT = "mig_creative_account_tenant"
#: A buyer with two accounts, a buyer with one, and a buyer with none.
_TWO_GRANTS = "p_two_grants"
_ONE_GRANT = "p_one_grant"
_NO_GRANT = "p_no_grant"
_FIRST = "acc_first"
_SECOND = "acc_second"


@pytest.fixture
def at_previous(migration_db):
    """The database at the revision before this one: the three buyers, their grants, and a buy on each account."""
    engine, db_url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Migration creative account",
        subdomain="mig-creative-account",
    )
    for account_id in (_FIRST, _SECOND):
        seed_account(engine, tenant_id=_TENANT, account_id=account_id, domain=None, operator=None)
    with engine.begin() as conn:
        for principal_id in (_TWO_GRANTS, _ONE_GRANT, _NO_GRANT):
            conn.execute(
                text(
                    "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, token_prefix) "
                    "VALUES (:tid, :pid, 'Principal', '{}'::jsonb, :hash, 'mig')"
                ),
                {"tid": _TENANT, "pid": principal_id, "hash": f"hash_{principal_id}"},
            )
        for principal_id, account_id in ((_TWO_GRANTS, _FIRST), (_TWO_GRANTS, _SECOND), (_ONE_GRANT, _FIRST)):
            conn.execute(
                text(
                    "INSERT INTO agent_account_access (tenant_id, principal_id, account_id) VALUES (:tid, :pid, :aid)"
                ),
                {"tid": _TENANT, "pid": principal_id, "aid": account_id},
            )
        for account_id in (_FIRST, _SECOND):
            conn.execute(
                text(
                    "INSERT INTO media_buys (media_buy_id, tenant_id, principal_id, order_name, advertiser_name, "
                    "start_date, end_date, status, raw_request, account_id) VALUES (:mbid, :tid, :pid, 'Order', "
                    "'Advertiser', DATE '2026-01-10', DATE '2026-01-20', 'active', '{}'::jsonb, :aid)"
                ),
                {"mbid": f"mb_{account_id}", "tid": _TENANT, "pid": _TWO_GRANTS, "aid": account_id},
            )
            conn.execute(
                text(
                    "INSERT INTO media_packages (media_buy_id, package_id, package_config) "
                    "VALUES (:mbid, 'pkg_1', '{}'::jsonb)"
                ),
                {"mbid": f"mb_{account_id}"},
            )
    return engine, db_url


def _seed_creative(engine, creative_id: str, principal_id: str, *, assigned_on: tuple[str, ...] = ()) -> None:
    """A creative as the library stored it before this revision, assigned to the buy on each of *assigned_on*."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO creatives (creative_id, tenant_id, principal_id, name, format_kind, status, data) "
                "VALUES (:cid, :tid, :pid, 'Creative', 'image', 'approved', '{}'::jsonb)"
            ),
            {"cid": creative_id, "tid": _TENANT, "pid": principal_id},
        )
        for account_id in assigned_on:
            _seed_assignment(conn, creative_id, principal_id, f"mb_{account_id}")


def _seed_assignment(
    conn, creative_id: str, principal_id: str, media_buy_id: str, account_id: str | None = None
) -> None:
    columns = "assignment_id, tenant_id, creative_id, principal_id, media_buy_id, package_id, weight"
    values = ":aid, :tid, :cid, :pid, :mbid, 'pkg_1', 100"
    if account_id is not None:
        columns, values = f"{columns}, account_id", f"{values}, :acc"
    conn.execute(
        text(f"INSERT INTO creative_assignments ({columns}) VALUES ({values})"),
        {
            "aid": f"as_{creative_id}_{media_buy_id}",
            "tid": _TENANT,
            "cid": creative_id,
            "pid": principal_id,
            "mbid": media_buy_id,
            "acc": account_id,
        },
    )


def _seed_review_step(engine, step_id: str, principal_id: str, creative_id: str) -> None:
    """A creative-approval step a sync of *principal_id* opened for *creative_id*, with its mapping."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO contexts (context_id, tenant_id, principal_id, conversation_history) "
                "VALUES (:ctx, :tid, :pid, '[]'::jsonb) ON CONFLICT DO NOTHING"
            ),
            {"ctx": f"ctx_{principal_id}", "tid": _TENANT, "pid": principal_id},
        )
        conn.execute(
            text(
                "INSERT INTO workflow_steps (step_id, context_id, step_type, status, owner, comments) "
                "VALUES (:sid, :ctx, 'creative_approval', 'requires_approval', 'publisher', '[]'::jsonb)"
            ),
            {"sid": step_id, "ctx": f"ctx_{principal_id}"},
        )
        conn.execute(
            text(
                "INSERT INTO object_workflow_mapping (object_type, object_id, step_id, action) "
                "VALUES ('creative', :cid, :sid, 'approval_required')"
            ),
            {"cid": creative_id, "sid": step_id},
        )


def _columns(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {column["name"] for column in inspect(conn).get_columns(table)}


def _primary_key(engine, table: str) -> list[str]:
    with engine.connect() as conn:
        return inspect(conn).get_pk_constraint(table)["constrained_columns"]


def _stored(engine, sql: str) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(sql), {"tid": _TENANT}).all()]


def test_upgrade_binds_each_creative_to_the_one_account_its_rows_name(at_previous):
    engine, db_url = at_previous
    _seed_creative(engine, "cr_assigned", _TWO_GRANTS, assigned_on=(_SECOND,))
    _seed_creative(engine, "cr_one_grant", _ONE_GRANT)
    _seed_review_step(engine, "step_assigned", _TWO_GRANTS, "cr_assigned")
    # A mapping naming a creative the library no longer holds links its step to nothing.
    _seed_review_step(engine, "step_orphan", _TWO_GRANTS, "cr_deleted")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO creative_reviews (review_id, creative_id, tenant_id, principal_id, review_type, "
                "human_override, final_decision) VALUES ('rv_1', 'cr_assigned', :tid, :pid, 'human', false, 'approved')"
            ),
            {"tid": _TENANT, "pid": _TWO_GRANTS},
        )

    run_alembic_upgrade(db_url, _REVISION)

    assert _primary_key(engine, "creatives") == ["creative_id", "tenant_id", "principal_id", "account_id"]
    assert _stored(engine, "SELECT creative_id, account_id FROM creatives WHERE tenant_id = :tid ORDER BY 1") == [
        ("cr_assigned", _SECOND),
        ("cr_one_grant", _FIRST),
    ]
    assert _stored(engine, "SELECT creative_id, account_id FROM creative_assignments WHERE tenant_id = :tid") == [
        ("cr_assigned", _SECOND)
    ]
    assert _stored(engine, "SELECT creative_id, account_id FROM creative_reviews WHERE tenant_id = :tid") == [
        ("cr_assigned", _SECOND)
    ]
    assert _stored(
        engine,
        "SELECT object_id, account_id, step_id FROM object_workflow_mapping WHERE object_type = 'creative' ORDER BY 1",
    ) == [("cr_assigned", _SECOND, "step_assigned")]
    # A creative mapping names its account.
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO object_workflow_mapping (object_type, object_id, step_id, action) "
                "VALUES ('creative', 'cr_assigned', 'step_assigned', 'approval_required')"
            )
        )
    # A creative is assigned only to a buy on its own account.
    with pytest.raises(IntegrityError), engine.begin() as conn:
        _seed_assignment(conn, "cr_assigned", _TWO_GRANTS, f"mb_{_FIRST}", account_id=_SECOND)


def test_upgrade_aborts_on_creatives_no_rule_binds_and_changes_nothing(at_previous):
    engine, db_url = at_previous
    _seed_creative(engine, "cr_both_accounts", _TWO_GRANTS, assigned_on=(_FIRST, _SECOND))
    _seed_creative(engine, "cr_unassigned_two_grants", _TWO_GRANTS)
    _seed_creative(engine, "cr_unassigned_no_grant", _NO_GRANT)
    _seed_creative(engine, "cr_one_grant", _ONE_GRANT)

    with pytest.raises(RuntimeError) as aborted:
        run_alembic_upgrade(db_url, _REVISION)

    assert str(aborted.value) == (
        "3 creatives name no single account: each is assigned to buys on several accounts, "
        "or is unassigned and its principal holds a grant to no account or to several; assign each an account"
    )
    assert "account_id" not in _columns(engine, "creatives"), "the upgrade must not bind a creative itself"


def test_downgrade_restores_the_key_without_the_account(at_previous):
    engine, db_url = at_previous
    _seed_creative(engine, "cr_assigned", _TWO_GRANTS, assigned_on=(_SECOND,))
    _seed_review_step(engine, "step_assigned", _TWO_GRANTS, "cr_assigned")
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    assert _primary_key(engine, "creatives") == ["creative_id", "tenant_id", "principal_id"]
    for table in ("creatives", "creative_assignments", "creative_reviews", "object_workflow_mapping"):
        assert "account_id" not in _columns(engine, table), table
    assert _stored(engine, "SELECT creative_id, media_buy_id FROM creative_assignments WHERE tenant_id = :tid") == [
        ("cr_assigned", f"mb_{_SECOND}")
    ]
    assert _stored(engine, "SELECT object_id, step_id FROM object_workflow_mapping WHERE object_type = 'creative'") == [
        ("cr_assigned", "step_assigned")
    ]


def test_downgrade_refuses_a_creative_id_held_on_two_accounts(at_previous):
    engine, db_url = at_previous
    _seed_creative(engine, "cr_shared", _TWO_GRANTS, assigned_on=(_SECOND,))
    run_alembic_upgrade(db_url, _REVISION)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO creatives (creative_id, tenant_id, principal_id, account_id, name, format_kind, status, "
                "data) VALUES ('cr_shared', :tid, :pid, :aid, 'Creative', 'image', 'approved', '{}'::jsonb)"
            ),
            {"tid": _TENANT, "pid": _TWO_GRANTS, "aid": _FIRST},
        )

    with pytest.raises(RuntimeError) as refused:
        run_alembic_downgrade(db_url, _PREVIOUS)

    assert str(refused.value) == (
        "1 creative ids are held on more than one account of their principal; "
        "the key without the account cannot hold both"
    )
    assert "account_id" in _columns(engine, "creatives")
