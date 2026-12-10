"""The catalog-only RFC #2529 prerequisite upgrades main and reverses its own schema.

Historical package attribution belongs to the downstream purchase-binding revision.
SQL seeds the real predecessor columns that the new ORM deliberately no longer exposes.
"""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tests.factories import TenantFactory
from tests.integration.migration_helpers import (
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    seed_product,
)
from tests.utils.database_helpers import bind_factories_to_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_PREVIOUS = "cd97752b50a2"
_REVISION = "0a9ec5c741d2"
_TENANT = "publication-migration"
_DRAFT = "unconfigured-publication"


def _legacy_rows(engine, connection_table):
    with engine.connect() as conn:
        return {
            "products": conn.execute(
                text("SELECT tenant_id,product_id,name,implementation_config FROM products ORDER BY 1,2")
            ).all(),
            "connections": conn.execute(
                text(
                    "SELECT tenant_id,adapter_type,mock_manual_approval_required "
                    f"FROM {connection_table} ORDER BY tenant_id"
                )
            ).all(),
        }


def test_catalog_upgrade_uses_only_original_owners_and_downgrade_preserves_main_rows(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Catalog migration",
        subdomain="catalog-migration",
    )
    with Session(engine) as session, bind_factories_to_session(session):
        TenantFactory(tenant_id=_DRAFT, advertising_policy=None)
    seed_product(
        engine,
        tenant_id=_TENANT,
        product_id="catalog",
        implementation_config={"daily_impressions": 1250, "auto_create_enabled": False},
    )
    seed_product(engine, tenant_id=_DRAFT, product_id="draft")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id,adapter_type,mock_manual_approval_required) "
                "VALUES (:tenant,'mock',true)"
            ),
            {"tenant": _TENANT},
        )
    before = _legacy_rows(engine, "adapter_config")
    package_columns = {column["name"] for column in inspect(engine).get_columns("media_packages")}

    run_alembic_upgrade(url, _REVISION)

    assert inspect(engine).has_table("product_versions")
    assert inspect(engine).has_table("product_connections")
    assert not inspect(engine).has_table("adapter_config")
    assert {column["name"] for column in inspect(engine).get_columns("media_packages")} == package_columns
    assert _legacy_rows(engine, "ad_server_connections") == before
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT tenant_id,product_id,connection_id FROM product_connections ORDER BY 1,2,3")
        ).all() == [(_TENANT, "catalog", _TENANT)]
        membership = conn.execute(text("SELECT config_document,requires_review FROM product_connections")).one()
        assert membership.config_document["daily_impressions"] == 1250
        assert membership.requires_review is True
        version = conn.execute(
            text(
                "SELECT v.terms FROM products p JOIN product_versions v ON v.version_id=p.published_version_id "
                "WHERE p.tenant_id=:tenant AND p.product_id='catalog'"
            ),
            {"tenant": _TENANT},
        ).scalar_one()
        assert set(version["connections"]) == {_TENANT}
        assert version["connections"][_TENANT] == {
            "adapter_key": "mock",
            "document": membership.config_document,
            "review": True,
        }
        assert (
            conn.execute(
                text("SELECT terms->'connections' FROM product_versions WHERE tenant_id=:tenant"), {"tenant": _DRAFT}
            ).scalar_one()
            == {}
        )
    with pytest.raises(IntegrityError, match="fk_product_connections_connection"), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO product_connections (tenant_id,product_id,connection_id,config_document) "
                "VALUES (:tenant,'draft',:foreign,'{}'::jsonb)"
            ),
            {"tenant": _DRAFT, "foreign": _TENANT},
        )

    # An opaque new connection cannot become the historical default on downgrade.
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ad_server_connections (tenant_id,connection_id,adapter_type) "
                "VALUES (:tenant,'opaque-extra','mock')"
            ),
            {"tenant": _TENANT},
        )
        conn.execute(
            text(
                "INSERT INTO product_connections (tenant_id,product_id,connection_id,config_document) "
                "VALUES (:tenant,'catalog','opaque-extra','{}'::jsonb)"
            ),
            {"tenant": _TENANT},
        )
    run_alembic_downgrade(url, _PREVIOUS)
    assert inspect(engine).has_table("adapter_config")
    assert not inspect(engine).has_table("ad_server_connections")
    assert not inspect(engine).has_table("product_versions")
    assert not inspect(engine).has_table("product_connections")
    assert "published_version_id" not in {column["name"] for column in inspect(engine).get_columns("products")}
    assert {column["name"] for column in inspect(engine).get_columns("media_packages")} == package_columns
    assert _legacy_rows(engine, "adapter_config") == before

    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT tenant_id,product_id,connection_id FROM product_connections ORDER BY 1,2,3")
        ).all() == [(_TENANT, "catalog", _TENANT)]
