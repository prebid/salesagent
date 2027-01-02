"""A package books a product its tenant holds: the migration adds the keys and refuses data that breaks them.

Covers alembic revision 7c4e2a9d1f63 (#2964). The integration suite builds its schema with
``Base.metadata.create_all``, so nothing else runs this revision's SQL, and its refusals fire
only against rows that no writer produces: a package naming a product its tenant doesn't hold,
and a buy that holds no package.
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
    seed_media_buy,
    seed_principal,
    seed_product,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "7c4e2a9d1f63"
_PREVIOUS = "3cbc20ff3d72"
_TENANT = "mig_pkg_product_tenant"
_PRINCIPAL = "mig_pkg_product_principal"
_ACCOUNT = "mig_pkg_product_account"
_PRODUCT = "mig_pkg_product"


@pytest.fixture
def at_previous(migration_db):
    """The database at the revision before this one: a tenant with a principal, an account and a product."""
    engine, db_url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Migration Package Product",
        subdomain="mig-pkg-product",
    )
    seed_account(engine, tenant_id=_TENANT, account_id=_ACCOUNT, domain=None, operator=None)
    seed_product(engine, tenant_id=_TENANT, product_id=_PRODUCT)
    seed_principal(engine, tenant_id=_TENANT, principal_id=_PRINCIPAL)
    return engine, db_url


def _seed_buy(engine, media_buy_id: str, *product_ids: str) -> None:
    """A buy with one package per *product_ids* entry, each booking that product."""
    seed_media_buy(engine, media_buy_id=media_buy_id, tenant_id=_TENANT, principal_id=_PRINCIPAL, account_id=_ACCOUNT)
    with engine.begin() as conn:
        for index, product_id in enumerate(product_ids):
            conn.execute(
                text(
                    "INSERT INTO media_packages (media_buy_id, package_id, package_config) "
                    "VALUES (:mbid, :pkg, CAST(:config AS jsonb))"
                ),
                {"mbid": media_buy_id, "pkg": f"pkg_{index}", "config": f'{{"product_id": "{product_id}"}}'},
            )


def _columns(engine) -> set[str]:
    with engine.connect() as conn:
        return {column["name"] for column in inspect(conn).get_columns("media_packages")}


def test_upgrade_keys_each_package_to_its_tenant_and_product(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_booked", _PRODUCT)

    run_alembic_upgrade(db_url, _REVISION)

    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT tenant_id, product_id FROM media_packages WHERE media_buy_id = 'mb_booked'")
        ).one()
    assert tuple(stored) == (_TENANT, _PRODUCT)
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("DELETE FROM products WHERE tenant_id = :tid AND product_id = :pid"), {"tid": _TENANT, "pid": _PRODUCT}
        )


def test_downgrade_removes_the_keys_and_keeps_the_packages(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_booked", _PRODUCT)
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    assert {"tenant_id", "product_id"}.isdisjoint(_columns(engine))
    with engine.connect() as conn:
        kept = conn.execute(text("SELECT count(*) FROM media_packages WHERE media_buy_id = 'mb_booked'")).scalar()
    assert kept == 1


def test_upgrade_aborts_on_a_package_whose_product_the_tenant_does_not_hold(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_booked", _PRODUCT)
    _seed_buy(engine, "mb_unheld", "mig_pkg_product_deleted")

    with pytest.raises(RuntimeError) as aborted:
        run_alembic_upgrade(db_url, _REVISION)

    assert str(aborted.value) == (
        "1 media packages book no product their tenant holds; "
        "restore each product under its product_id, or delete the package"
    )
    assert "product_id" not in _columns(engine)


def test_upgrade_aborts_on_a_buy_that_holds_no_package(at_previous):
    engine, db_url = at_previous
    _seed_buy(engine, "mb_booked", _PRODUCT)
    _seed_buy(engine, "mb_empty")

    with pytest.raises(RuntimeError) as aborted:
        run_alembic_upgrade(db_url, _REVISION)

    assert str(aborted.value) == "1 media buys hold no package; add each its package rows, or delete the buy"
    assert "tenant_id" not in _columns(engine)
