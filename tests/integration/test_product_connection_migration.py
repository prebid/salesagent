"""Historical purchases need explicit original terms and package-to-connection evidence.

Catalog membership/backfill and downgrade are graded by the upstream prerequisite.
This module grades only the downstream f1 purchase-binding revision.
"""

import pytest
from sqlalchemy import bindparam, inspect, text

from src.core.adapter_types import Placement
from src.core.database.json_type import JSONType
from src.core.database.models import AdapterConfig, Product, Tenant
from src.core.database.repositories.placement import PlacementRepository
from src.core.database.repositories.product import ProductRepository
from tests.factories import AdapterConfigFactory, MediaBuyFactory, PricingOptionFactory, ProductFactory
from tests.factories.media_buy import booked_request
from tests.integration.migration_helpers import (
    booked_product_evidence,
    purchase_migration_rows,
    reset_to_revision,
    run_alembic_downgrade,
    upgrade_with_booked_evidence,
)
from tests.utils.database_helpers import bound_factory_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_PREVIOUS = "578f77e0aae3"
_REVISION = "f1c52c44a379"
_TENANT = "product-membership-migration"


@pytest.fixture
def previous(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_REVISION,
        tenant_id=_TENANT,
        tenant_name="Historical purchases",
        subdomain="product-membership",
    )
    with bound_factory_session(bind=engine) as session:
        tenant = session.get(Tenant, _TENANT)
        AdapterConfigFactory(tenant=tenant, connection_id=_TENANT, adapter_type="mock")
        AdapterConfigFactory(tenant=tenant, connection_id="opaque-extra", adapter_type="mock")
        product = ProductFactory(
            tenant=tenant,
            product_id="catalog",
            implementation_config={"daily_impressions": 1250, "auto_create_enabled": False},
        )
        PricingOptionFactory(product=product)
        ProductRepository(session, _TENANT).add_connection(product.product_id, _TENANT)
        session.commit()
    return engine, url


def _booked_source(engine, buy_id, connection_id, *, product_id="catalog", explicit_package=True):
    with bound_factory_session(bind=engine) as session:
        tenant = session.get(Tenant, _TENANT)
        product = session.get(Product, (_TENANT, product_id))
        if product is None:
            product = ProductFactory(tenant=tenant, product_id=product_id)
            PricingOptionFactory(product=product)
            ProductRepository(session, _TENANT).add_connection(product_id, connection_id)
        [option] = product.pricing_options
        buy = MediaBuyFactory(tenant=tenant, media_buy_id=buy_id, raw_request=booked_request(product, option, "pkg"))
        [package] = buy.packages
        evidence = booked_product_evidence(package)
        if connection_id is not None:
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
        return evidence


def _assert_refused_without_writes(engine, url, path, evidence, match):
    before = purchase_migration_rows(engine)
    with pytest.raises(RuntimeError, match=match) as error:
        upgrade_with_booked_evidence(url, _REVISION, path, evidence)
    assert "booked_version_id" not in {column["name"] for column in inspect(engine).get_columns("media_packages")}
    assert purchase_migration_rows(engine) == before
    return str(error.value)


def test_upgrade_preserves_withdrawn_catalog_history_from_its_actual_booked_terms(previous, tmp_path):
    engine, url = previous
    current = _booked_source(engine, "order-only-package", _TENANT)
    withdrawn = _booked_source(engine, "deleted-catalog-history", "opaque-extra", product_id="withdrawn")
    with bound_factory_session(bind=engine) as session:
        session.delete(session.get(Product, (_TENANT, "withdrawn")))
        session.commit()
    run_alembic_downgrade(url, _PREVIOUS)
    before = purchase_migration_rows(engine)
    upgrade_with_booked_evidence(url, _REVISION, tmp_path / "purchases.json", [current, withdrawn])
    with engine.connect() as conn:
        bought = conn.execute(
            text(
                "SELECT p.media_buy_id,v.terms FROM media_packages p "
                "JOIN product_versions v ON v.version_id=p.booked_version_id ORDER BY p.media_buy_id"
            )
        ).all()
        assert bought == [(withdrawn["media_buy_id"], withdrawn["terms"]), (current["media_buy_id"], current["terms"])]
        assert conn.scalar(text("SELECT count(*) FROM products WHERE product_id='withdrawn'")) == 0
        for table in (
            "products",
            "product_connections",
            "media_buy_placements",
            "ad_server_connections",
            "package_placements",
        ):
            assert (
                conn.execute(
                    text(f"SELECT to_jsonb(held), xmin::text FROM {table} held ORDER BY to_jsonb(held)::text")
                ).all()
                == before[table]
            )
        assert conn.execute(
            text("SELECT media_buy_id,package_id,package_config FROM media_packages ORDER BY 1,2")
        ).all() == [
            (row[0]["media_buy_id"], row[0]["package_id"], row[0]["package_config"])
            for row in sorted(before["media_packages"], key=lambda row: (row[0]["media_buy_id"], row[0]["package_id"]))
        ]


@pytest.mark.parametrize("reference", [None, 123, "", "  "])
def test_missing_or_malformed_explicit_product_reference_refuses_without_coercion(previous, tmp_path, reference):
    engine, url = previous
    evidence = _booked_source(engine, "invalid-product-reference", _TENANT)
    run_alembic_downgrade(url, _PREVIOUS)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE media_packages SET package_config=:config "
                "WHERE media_buy_id='invalid-product-reference' AND package_id='pkg'"
            ).bindparams(bindparam("config", type_=JSONType())),
            {"config": {"product_id": reference}},
        )
    _assert_refused_without_writes(
        engine, url, tmp_path / "malformed.json", [evidence], "missing or malformed explicit product attribution"
    )


def test_booked_existing_product_without_original_owner_refuses(previous, tmp_path):
    engine, url = previous
    evidence = _booked_source(engine, "no-original-owner", None)
    with bound_factory_session(bind=engine) as session:
        session.delete(session.get(AdapterConfig, _TENANT))
        session.commit()
    run_alembic_downgrade(url, _PREVIOUS)
    reason = _assert_refused_without_writes(
        engine, url, tmp_path / "missing-owner.json", [evidence], "unknown connection"
    )
    assert "no-original-owner" in reason


def test_all_row_preflight_refuses_conflict_and_bare_order_before_ddl_or_writes(previous, tmp_path):
    engine, url = previous
    valid = _booked_source(engine, "valid-buy", _TENANT)
    conflicting = _booked_source(engine, "conflict-buy", "opaque-extra")
    bare = _booked_source(engine, "bare-buy", _TENANT, explicit_package=False)
    run_alembic_downgrade(url, _PREVIOUS)
    reason = _assert_refused_without_writes(
        engine, url, tmp_path / "conflicts.json", [valid, conflicting, bare], "Product version preflight"
    )
    assert "conflict-buy" in reason
    assert "bare-buy" in reason
    assert "valid-buy" not in reason
