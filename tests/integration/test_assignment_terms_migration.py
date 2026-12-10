"""Assignment representation upgrade preserves historical terms; downgrade is explicitly lossy.

Raw SQL belongs here: the current ORM cannot express the predecessor's weight column.
"""

import json

import pytest
from sqlalchemy import Float, Integer, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.integration.migration_helpers import reset_to_revision, run_alembic_downgrade, run_alembic_upgrade

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_PREVIOUS = "c82f6b9d1a40"
_REVISION = "578f77e0aae3"


@pytest.fixture
def previous(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id="assignment-migration",
        tenant_name="Assignment migration",
        subdomain="assignment-migration",
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, token_prefix) "
                "VALUES ('assignment-migration', 'buyer', 'Buyer', '{}', 'assignment-hash', 'assign-prefix')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media_buys (tenant_id, media_buy_id, principal_id, order_name, advertiser_name, "
                "start_date, end_date, status, raw_request) VALUES "
                "('assignment-migration', 'buy', 'buyer', 'Order', 'Buyer', '2026-01-01', '2026-02-01', "
                "'pending_approval', '{}')"
            )
        )
        conn.execute(
            text("INSERT INTO media_packages (media_buy_id, package_id, package_config) VALUES ('buy', 'pkg', '{}')")
        )
    _insert_assignment(engine, "legacy-zero", 0, placement_ids=["legacy-top"])
    _insert_assignment(engine, "legacy-weighted", 75)
    _insert_assignment(engine, "legacy-100", 100)
    _insert_assignment(engine, "legacy-empty", 100, placement_ids=[])
    return engine, url


def _insert_assignment(engine, creative_id, weight, *, placement_ids=None, **extra):
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO creatives (creative_id, tenant_id, principal_id, name, format_kind, data, status) "
                "VALUES (:cid, 'assignment-migration', 'buyer', 'Creative', 'display', '{}', 'approved')"
            ),
            {"cid": creative_id},
        )
        values = {"placement_ids": placement_ids, **extra}
        conn.execute(
            text(
                "INSERT INTO creative_assignments (assignment_id, tenant_id, principal_id, creative_id, "
                f"media_buy_id, package_id, weight, {', '.join(values)}) VALUES "
                "(:cid, 'assignment-migration', 'buyer', :cid, 'buy', 'pkg', :weight, "
                f"{', '.join(f'CAST(:{column} AS jsonb)' for column in values)})"
            ),
            {
                "cid": creative_id,
                "weight": weight,
                **{column: None if value is None else json.dumps(value) for column, value in values.items()},
            },
        )


def test_upgrade_preserves_legacy_terms_and_accepts_optional_fractional_weights(previous):
    engine, url = previous
    run_alembic_upgrade(url, _REVISION)
    columns = {column["name"]: column for column in inspect(engine).get_columns("creative_assignments")}
    assert isinstance(columns["weight"]["type"], Float)
    assert columns["weight"]["nullable"] is True
    assert columns["weight"]["default"] is None
    with engine.connect() as conn:
        assert conn.execute(
            text(
                "SELECT creative_id, weight, placement_ids, placement_refs FROM creative_assignments ORDER BY creative_id"
            )
        ).all() == [
            ("legacy-100", 100, None, None),
            ("legacy-empty", 100, [], None),
            ("legacy-weighted", 75, None, None),
            ("legacy-zero", 0, ["legacy-top"], None),
        ]
    _insert_assignment(engine, "unweighted", None)
    _insert_assignment(engine, "fractional", 0.25)
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT weight FROM creative_assignments WHERE creative_id='unweighted'")).scalar_one()
            is None
        )
        assert (
            conn.execute(text("SELECT weight FROM creative_assignments WHERE creative_id='fractional'")).scalar_one()
            == 0.25
        )


def test_downgrade_retains_representable_routes_without_broadening_publisher_routes(previous):
    engine, url = previous
    run_alembic_upgrade(url, _REVISION)
    _insert_assignment(engine, "unweighted", None)
    _insert_assignment(engine, "fractional", 0.75)
    _insert_assignment(engine, "product-ref", 25, placement_refs=[{"placement_id": "sidebar"}])
    _insert_assignment(
        engine,
        "publisher-ref",
        25,
        placement_refs=[{"publisher_domain": "publisher.example", "placement_id": "top"}],
    )
    run_alembic_downgrade(url, _PREVIOUS)
    columns = {column["name"]: column for column in inspect(engine).get_columns("creative_assignments")}
    assert "placement_refs" not in columns
    assert isinstance(columns["weight"]["type"], Integer)
    assert columns["weight"]["nullable"] is False
    assert columns["weight"]["default"] is not None
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT creative_id, weight, placement_ids FROM creative_assignments ORDER BY creative_id")
        ).all() == [
            ("fractional", 1, None),
            ("legacy-100", 100, None),
            ("legacy-empty", 100, []),
            ("legacy-weighted", 75, None),
            ("legacy-zero", 0, ["legacy-top"]),
            ("product-ref", 25, ["sidebar"]),
            ("unweighted", 100, None),
        ]
        assert conn.execute(text("SELECT count(*) FROM creatives WHERE creative_id='publisher-ref'")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM media_buys WHERE media_buy_id='buy'")).scalar_one() == 1
    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM creative_assignments")).scalar_one() == 7


@pytest.mark.parametrize(
    ("refs", "ids", "constraint"),
    [
        ([], None, "ck_creative_assignments_refs_nonempty"),
        ([{"placement_id": "canonical-top"}], ["legacy-top"], "ck_creative_assignments_one_route"),
    ],
    ids=["empty-canonical", "contradictory"],
)
def test_database_refuses_unrepresentable_routes(previous, refs, ids, constraint):
    engine, url = previous
    run_alembic_upgrade(url, _REVISION)
    with pytest.raises(IntegrityError, match=constraint):
        _insert_assignment(engine, "invalid", 25, placement_ids=ids, placement_refs=refs)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM creative_assignments")).scalar_one() == 4
