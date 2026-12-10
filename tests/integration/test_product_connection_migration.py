"""Historical membership uses explicit placement evidence, never a guessed tenant default.

Factories seed the actual predecessor owners; SQL assertions grade schema and row writes.
"""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from src.core.adapter_types import Placement
from src.core.database.models import AdapterConfig, Tenant
from src.core.database.repositories.placement import PlacementRepository
from src.core.database.repositories.product import ProductRepository
from tests.factories import AdapterConfigFactory, MediaBuyFactory, MediaPackageFactory, ProductFactory, TenantFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.media_buy import request_package
from tests.integration.migration_helpers import reset_to_revision, run_alembic_downgrade, run_alembic_upgrade
from tests.utils.database_helpers import bound_factory_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_PREVIOUS = "578f77e0aae3"
_REVISION = "be7d110cbee6"
_TENANT = "product-membership-migration"


@pytest.fixture
def previous(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_PREVIOUS,
        tenant_id=_TENANT,
        tenant_name="Product membership",
        subdomain="product-membership",
    )
    # Seed with current factories before establishing the historical schema.
    run_alembic_upgrade(url, "head")
    with bound_factory_session(bind=engine) as session:
        tenant = session.get(Tenant, _TENANT)
        AdapterConfigFactory(
            tenant=tenant, connection_id=_TENANT, adapter_type="mock", config_json={"historical": True}
        )
        AdapterConfigFactory(tenant=tenant, connection_id="opaque-extra", adapter_type="mock")
        draft = TenantFactory(tenant_id="draft-tenant")
        ProductFactory(
            tenant=tenant,
            product_id="catalog",
            implementation_config={"daily_impressions": 1250, "auto_create_enabled": False},
        )
        ProductFactory(tenant=draft, product_id="draft")
        ProductFactory(tenant=draft, product_id="deleted-product")
    return engine, url


def _booked_source(engine, buy_id, connection_id, *, product_id="catalog", explicit_package=True):
    with bound_factory_session(bind=engine) as session:
        tenant = session.get(Tenant, _TENANT)
        buy = MediaBuyFactory(
            tenant=tenant,
            media_buy_id=buy_id,
            raw_request={
                "packages": [
                    request_package(
                        product_id=product_id if isinstance(product_id, str) else "catalog", package_id="pkg"
                    )
                ],
                "account": {"account_id": DEFAULT_TEST_ACCOUNT_ID},
            },
        )
        package = MediaPackageFactory(media_buy=buy, package_id="pkg")
        # The historical JSON column itself permits malformed/missing attribution.
        # Factory request validation is not the subject of this migration preflight.
        package.package_config = {"product_id": product_id}
        session.commit()
        PlacementRepository(session, _TENANT).save(
            Placement(
                media_buy_id=buy_id,
                connection_id=connection_id,
                advertiser_id="advertiser-reference",
                order_id=buy_id,
                line_items={"pkg": ()} if explicit_package else {},
            )
        )
        session.commit()


def _source_rows(engine):
    with engine.connect() as conn:
        return {
            "products": conn.execute(
                text("SELECT tenant_id, product_id, xmin::text, implementation_config FROM products ORDER BY 1, 2")
            ).all(),
            "placements": conn.execute(
                text("SELECT media_buy_id, connection_id, xmin::text FROM media_buy_placements ORDER BY 1, 2")
            ).all(),
            "connections": conn.execute(
                text("SELECT connection_id, xmin::text, config_json FROM ad_server_connections ORDER BY 1")
            ).all(),
            "packages": conn.execute(
                text("SELECT media_buy_id, package_id, xmin::text, package_config FROM media_packages ORDER BY 1, 2")
            ).all(),
            "package_placements": conn.execute(
                text(
                    "SELECT media_buy_id, package_id, connection_id, xmin::text, line_item_ids "
                    "FROM package_placements ORDER BY 1, 2, 3"
                )
            ).all(),
        }


def test_upgrade_binds_only_actual_original_and_preserves_deleted_product_history(previous):
    engine, url = previous
    _booked_source(engine, "order-only-package", _TENANT)
    _booked_source(engine, "deleted-catalog-history", "opaque-extra", product_id="deleted-product")
    run_alembic_downgrade(url, _PREVIOUS)
    before = _source_rows(engine)
    run_alembic_upgrade(url, _REVISION)
    assert inspect(engine).has_table("product_connections"), "fresh product membership must have an authoritative table"
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT tenant_id, product_id, connection_id FROM product_connections ORDER BY 1, 2, 3")
        ).all() == [(_TENANT, "catalog", _TENANT)]
        pair = conn.execute(text("SELECT config_document, requires_review FROM product_connections")).one()
        assert pair.config_document["daily_impressions"] == 1250
        assert pair.requires_review is True
    assert _source_rows(engine) == before
    with pytest.raises(IntegrityError, match="fk_product_connections_connection"):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO product_connections (tenant_id, product_id, connection_id, config_document) "
                    "VALUES ('draft-tenant', 'draft', :cid, '{}'::jsonb)"
                ),
                {"cid": _TENANT},
            )
    # New multi-connection choices are deliberately lost on downgrade, not guessed.
    with bound_factory_session(bind=engine) as session:
        ProductRepository(session, _TENANT).add_connection("catalog", "opaque-extra")
        session.commit()
    run_alembic_downgrade(url, _PREVIOUS)
    assert not inspect(engine).has_table("product_connections")
    assert _source_rows(engine) == before


@pytest.mark.parametrize("reference", [None, 123, "", "  "])
def test_missing_or_malformed_explicit_product_reference_refuses_without_coercion(previous, reference):
    engine, url = previous
    _booked_source(engine, "invalid-product-reference", _TENANT, product_id=reference)
    run_alembic_downgrade(url, _PREVIOUS)
    before = _source_rows(engine)
    with pytest.raises(RuntimeError, match="missing or malformed explicit product attribution"):
        run_alembic_upgrade(url, _REVISION)
    assert not inspect(engine).has_table("product_connections")
    assert _source_rows(engine) == before


def test_booked_existing_product_without_original_owner_refuses(previous):
    engine, url = previous
    with bound_factory_session(bind=engine) as session:
        session.delete(session.get(AdapterConfig, _TENANT))
        session.commit()
    _booked_source(engine, "no-original-owner", "opaque-extra")
    run_alembic_downgrade(url, _PREVIOUS)
    before = _source_rows(engine)
    with pytest.raises(RuntimeError, match="no-original-owner"):
        run_alembic_upgrade(url, _REVISION)
    assert not inspect(engine).has_table("product_connections")
    assert _source_rows(engine) == before


def test_all_row_preflight_refuses_conflict_and_bare_order_before_ddl_or_writes(previous):
    engine, url = previous
    _booked_source(engine, "valid-buy", _TENANT)
    _booked_source(engine, "conflict-buy", "opaque-extra")
    _booked_source(engine, "bare-buy", _TENANT, explicit_package=False)
    run_alembic_downgrade(url, _PREVIOUS)
    before = _source_rows(engine)
    with pytest.raises(RuntimeError, match="Product connection preflight") as error:
        run_alembic_upgrade(url, _REVISION)
    assert "conflict-buy" in str(error.value)
    assert "bare-buy" in str(error.value)
    assert not inspect(engine).has_table("product_connections")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == _PREVIOUS
    assert _source_rows(engine) == before
