"""Private representation migration: real predecessor rows, supported lossy downgrade.

Only the changing assignment columns use SQL; all parent rows use owned factories.
"""

import json

import pytest
from sqlalchemy import Float, Integer, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.factories import CreativeFactory, MediaBuyFactory, PrincipalFactory, TenantFactory
from tests.integration.migration_helpers import reset_to_revision, run_alembic_downgrade, run_alembic_upgrade
from tests.utils.database_helpers import bound_factory_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_PREVIOUS = "cd97752b50a2"
_REVISION = "578f77e0aae3"


@pytest.fixture
def previous(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id="terms-migration",
        tenant_name="Terms migration",
        subdomain="terms-migration",
    )
    with bound_factory_session(bind=engine) as session:
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        buy = MediaBuyFactory(tenant=tenant, principal=principal)
        creatives = [CreativeFactory(tenant=tenant, principal=principal) for _ in range(6)]
        session.commit()
        keys = [
            {
                "assignment_id": f"terms-{index}",
                "tenant_id": tenant.tenant_id,
                "principal_id": principal.principal_id,
                "creative_id": creative.creative_id,
                "media_buy_id": buy.media_buy_id,
                "package_id": buy.packages[0].package_id,
            }
            for index, creative in enumerate(creatives)
        ]
    _insert(engine, keys[0], 0, ids=["legacy-top"])
    _insert(engine, keys[1], 75)
    return engine, url, keys


def _insert(engine, key, weight, *, ids=None, refs=None, canonical=False):
    # The current ORM intentionally cannot express predecessor Integer/no-refs schema.
    columns = {**key, "weight": weight, "placement_ids": None if ids is None else json.dumps(ids)}
    values = [f":{name}" for name in key] + [":weight", "CAST(:placement_ids AS jsonb)"]
    if canonical:
        columns["placement_refs"] = None if refs is None else json.dumps(refs)
        values.append("CAST(:placement_refs AS jsonb)")
    with engine.begin() as conn:
        conn.execute(
            text(f"INSERT INTO creative_assignments ({', '.join(columns)}) VALUES ({', '.join(values)})"),
            columns,
        )


def _terms(engine):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT assignment_id, weight, placement_ids FROM creative_assignments ORDER BY assignment_id")
        ).all()


def test_upgrade_preserves_legacy_rows_and_optional_fractional_weights(previous):
    engine, url, keys = previous
    before = _terms(engine)
    run_alembic_upgrade(url, _REVISION)
    columns = {column["name"]: column for column in inspect(engine).get_columns("creative_assignments")}
    assert isinstance(columns["weight"]["type"], Float)
    assert columns["weight"]["nullable"] is True
    assert columns["weight"]["default"] is None
    assert _terms(engine) == before
    _insert(engine, keys[2], None, canonical=True)
    _insert(engine, keys[3], 0.25, canonical=True)
    assert [row[1] for row in _terms(engine)] == [0, 75, None, 0.25]


def test_lossy_downgrade_preserves_parents_and_representable_routes(previous):
    engine, url, keys = previous
    run_alembic_upgrade(url, _REVISION)
    _insert(engine, keys[2], None, canonical=True)
    _insert(engine, keys[3], 0.25, refs=[{"placement_id": "local-top"}], canonical=True)
    _insert(
        engine,
        keys[4],
        20,
        refs=[{"publisher_domain": "publisher.example", "placement_id": "top"}],
        canonical=True,
    )
    run_alembic_downgrade(url, _PREVIOUS)
    assert "placement_refs" not in {column["name"] for column in inspect(engine).get_columns("creative_assignments")}
    columns = {column["name"]: column for column in inspect(engine).get_columns("creative_assignments")}
    assert isinstance(columns["weight"]["type"], Integer)
    assert [row[1:] for row in _terms(engine)] == [(0, ["legacy-top"]), (75, None), (100, None), (0, ["local-top"])]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM creatives")).scalar_one() == 6
        assert conn.execute(text("SELECT count(*) FROM media_buys")).scalar_one() == 1
    run_alembic_upgrade(url, _REVISION)
    assert len(_terms(engine)) == 4


@pytest.mark.parametrize(
    "refs,ids,constraint",
    [
        ([], None, "ck_creative_assignments_refs_nonempty"),
        ([{"placement_id": "top"}], ["legacy"], "ck_creative_assignments_one_route"),
    ],
)
def test_database_refuses_contradictory_or_empty_canonical_routes(previous, refs, ids, constraint):
    engine, url, keys = previous
    run_alembic_upgrade(url, _REVISION)
    before = _terms(engine)
    with pytest.raises(IntegrityError, match=constraint):
        _insert(engine, keys[2], 25, refs=refs, ids=ids, canonical=True)
    assert _terms(engine) == before
