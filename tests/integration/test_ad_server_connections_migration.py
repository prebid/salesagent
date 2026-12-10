"""Revision 1b1010d59e6d gives every tenant its ad-server connections and every product its one.

Covers alembic revision 1b1010d59e6d (#2890, RFC #2529 §6 step 1).

Runs against a MIGRATED database (``migration_db``): the ordinary integration fixtures build
the schema with ``Base.metadata.create_all`` at head, where no ``adapter_config`` row or
``tenants.ad_server`` value exists to convert.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from src.core.http_utils import hostname_of
from tests.integration.migration_helpers import (
    reset_migration_db,
    run_alembic_downgrade,
    run_alembic_upgrade,
    seed_product,
)
from tests.utils.database_helpers import vhost_for

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "1b1010d59e6d"
_PREVIOUS = "cd97752b50a2"


def _at_previous(migration_db):
    """The database one revision back, with no tenants: each test states its own rows."""
    return reset_migration_db(migration_db, _PREVIOUS)


def _seed_tenant(engine, tenant_id: str, *, ad_server: str | None, adapter_type: str | None = None) -> None:
    """A tenant as the previous revision stores it, with an ``adapter_config`` row when *adapter_type* is given."""
    vhost = vhost_for(tenant_id)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (tenant_id, name, subdomain, virtual_host, virtual_host_name, ad_server, is_active) "
                "VALUES (:tid, :tid, :tid, :vhost, :vname, :ad_server, true)"
            ),
            {"tid": tenant_id, "vhost": vhost, "vname": hostname_of(vhost), "ad_server": ad_server},
        )
        if adapter_type is not None:
            conn.execute(
                text("INSERT INTO adapter_config (tenant_id, adapter_type) VALUES (:tid, :type)"),
                {"tid": tenant_id, "type": adapter_type},
            )


def _connections(engine, tenant_id: str) -> list[tuple[str, str]]:
    with engine.begin() as conn:
        return [
            (row.connection_id, row.adapter_type)
            for row in conn.execute(
                text("SELECT connection_id, adapter_type FROM ad_server_connections WHERE tenant_id = :tid"),
                {"tid": tenant_id},
            )
        ]


def _product_connections(engine, tenant_id: str) -> set[str]:
    with engine.begin() as conn:
        return set(
            conn.execute(
                text("SELECT connection_id FROM products WHERE tenant_id = :tid"), {"tid": tenant_id}
            ).scalars()
        )


def _columns(engine, table: str) -> set[str]:
    with engine.begin() as conn:
        return {column["name"] for column in inspect(conn).get_columns(table)}


def test_every_product_books_on_its_tenants_connection(migration_db):
    """Each tenant gets one connection of the adapter it chose, and every product names it.

    The configured tenant keeps its row's adapter type. The tenant that names an ad server
    with no row gets a connection of that adapter, its operator's recorded choice. ``gam``
    and ``google_ad_manager`` are one adapter, so that pair converts rather than refuses.
    """
    engine, db_url = _at_previous(migration_db)
    _seed_tenant(engine, "mig_conn_gam", ad_server="gam", adapter_type="google_ad_manager")
    _seed_tenant(engine, "mig_conn_named", ad_server="mock")
    for tenant_id, product_id in [
        ("mig_conn_gam", "p_gam_1"),
        ("mig_conn_gam", "p_gam_2"),
        ("mig_conn_named", "p_named"),
    ]:
        seed_product(engine, tenant_id=tenant_id, product_id=product_id)

    run_alembic_upgrade(db_url, _REVISION)

    [(gam_connection, gam_type)] = _connections(engine, "mig_conn_gam")
    assert gam_type == "google_ad_manager"
    assert _product_connections(engine, "mig_conn_gam") == {gam_connection}
    [(named_connection, named_type)] = _connections(engine, "mig_conn_named")
    assert named_type == "mock"
    assert _product_connections(engine, "mig_conn_named") == {named_connection}
    assert "ad_server" not in _columns(engine, "tenants")


def test_a_tenant_that_chose_no_ad_server_keeps_no_connection(migration_db):
    """No row, no ``ad_server`` and no products: the tenant gets no connection, and no mock."""
    engine, db_url = _at_previous(migration_db)
    _seed_tenant(engine, "mig_conn_none", ad_server=None)

    run_alembic_upgrade(db_url, _REVISION)

    assert _connections(engine, "mig_conn_none") == []


@pytest.mark.parametrize(
    ("ad_server", "adapter_type", "with_product", "reason"),
    [
        (None, None, True, "has products but names no ad server"),
        ("kevel", "mock", False, "says ad_server='kevel' but its adapter_config says adapter_type='mock'"),
    ],
    ids=["products-without-an-ad-server", "ad-server-disagrees-with-its-row"],
)
def test_the_upgrade_refuses_a_tenant_it_cannot_convert_and_writes_nothing(
    migration_db, ad_server, adapter_type, with_product, reason
):
    """The refusal names the tenant and why, before any write (RFC #2529 §6)."""
    engine, db_url = _at_previous(migration_db)
    _seed_tenant(engine, "mig_conn_refused", ad_server=ad_server, adapter_type=adapter_type)
    if with_product:
        seed_product(engine, tenant_id="mig_conn_refused", product_id="p_refused")

    with pytest.raises(RuntimeError) as raised:
        run_alembic_upgrade(db_url, _REVISION)

    assert f"'mig_conn_refused' {reason}" in str(raised.value)
    assert "ad_server" in _columns(engine, "tenants"), "the refused upgrade dropped tenants.ad_server"
    assert "connection_id" not in _columns(engine, "adapter_config"), "the refused upgrade rekeyed adapter_config"


def test_the_database_refuses_a_product_on_another_tenants_connection(migration_db):
    """The composite foreign key makes a cross-tenant product unrepresentable."""
    engine, db_url = _at_previous(migration_db)
    _seed_tenant(engine, "mig_conn_a", ad_server="mock", adapter_type="mock")
    _seed_tenant(engine, "mig_conn_b", ad_server="mock", adapter_type="mock")
    seed_product(engine, tenant_id="mig_conn_a", product_id="p_a")
    run_alembic_upgrade(db_url, _REVISION)
    [(other_connection, _)] = _connections(engine, "mig_conn_b")

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("UPDATE products SET connection_id = :cid WHERE product_id = 'p_a'"), {"cid": other_connection}
        )


def test_the_downgrade_restores_ad_server_from_the_connection(migration_db):
    """Back one revision, each tenant's ``ad_server`` is its connection's adapter type again."""
    engine, db_url = _at_previous(migration_db)
    _seed_tenant(engine, "mig_conn_down", ad_server=None, adapter_type="kevel")
    seed_product(engine, tenant_id="mig_conn_down", product_id="p_down")
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    with engine.begin() as conn:
        ad_server = conn.execute(text("SELECT ad_server FROM tenants WHERE tenant_id = 'mig_conn_down'")).scalar_one()
        adapter_type = conn.execute(
            text("SELECT adapter_type FROM adapter_config WHERE tenant_id = 'mig_conn_down'")
        ).scalar_one()
    assert (ad_server, adapter_type) == ("kevel", "kevel")
    assert "connection_id" not in _columns(engine, "products")
