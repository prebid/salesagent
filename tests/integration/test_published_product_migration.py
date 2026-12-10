"""Reconcile pending purchases from purchase-time evidence before writing any rows."""

import json
import os
import subprocess
import sys
from copy import deepcopy

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from src.core.database.models import Tenant
from src.core.database.repositories.product import ProductRepository
from tests.factories import AdapterConfigFactory, MediaBuyFactory, PricingOptionFactory, ProductFactory
from tests.factories.media_buy import request_package
from tests.integration.migration_helpers import (
    booked_product_evidence,
    purchase_migration_rows,
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    upgrade_with_booked_evidence,
)
from tests.utils.database_helpers import bound_factory_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
REVISION = "f1c52c44a379"
PREVIOUS = "578f77e0aae3"


def test_reconcile_every_historical_package_before_writing(migration_db, tmp_path):
    tenant_id = "migration-version"
    engine, url = reset_to_revision(
        migration_db, revision=REVISION, tenant_id=tenant_id, tenant_name="Product versions", subdomain="versions"
    )
    with bound_factory_session(bind=engine) as session:
        tenant = session.get(Tenant, tenant_id)
        owner = AdapterConfigFactory(tenant=tenant, adapter_type="mock")
        product = ProductFactory(tenant=tenant)
        ProductRepository(session, tenant_id).add_connection(product.product_id, owner.connection_id)
        option = PricingOptionFactory(product=product)
        requested = request_package(product_id=product.product_id, pricing_option_id=option.pricing_option_id)
        buy = MediaBuyFactory(tenant=tenant, status="pending_approval", raw_request={"packages": [requested]})
        [package] = buy.packages
        booked_owner = owner.connection_id
        evidence = booked_product_evidence(package)

    run_alembic_downgrade(url, PREVIOUS)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE media_packages SET package_config=package_config::jsonb || "
                "jsonb_build_object('connection_id', CAST(:owner AS text)) WHERE media_buy_id=:buy"
            ),
            {"owner": booked_owner, "buy": evidence["media_buy_id"]},
        )
        conn.execute(text("UPDATE products SET name='Republished after sale' WHERE tenant_id=:t"), {"t": tenant_id})

    before = purchase_migration_rows(engine)
    with pytest.raises(RuntimeError, match="no booking-time evidence"):
        run_alembic_upgrade(url, REVISION)
    assert purchase_migration_rows(engine) == before
    assert "booked_version_id" not in {column["name"] for column in inspect(engine).get_columns("media_packages")}

    wrong_price = deepcopy(evidence)
    wrong_price["terms"]["pricing_options"][0]["rate"] += 1
    with pytest.raises(RuntimeError, match="inconsistent booking-time"):
        upgrade_with_booked_evidence(url, REVISION, tmp_path / "wrong-price.json", [wrong_price])
    assert purchase_migration_rows(engine) == before

    wrong_owner = deepcopy(evidence)
    wrong_owner["terms"]["connections"] = {"unbought-connection": next(iter(evidence["terms"]["connections"].values()))}
    with pytest.raises(RuntimeError, match="inconsistent booking-time"):
        upgrade_with_booked_evidence(url, REVISION, tmp_path / "wrong-owner.json", [wrong_owner])
    assert purchase_migration_rows(engine) == before

    wrong_adapter = deepcopy(evidence)
    wrong_adapter["terms"]["connections"][booked_owner]["adapter_key"] = "gam"
    with pytest.raises(RuntimeError, match="rejected its product document"):
        upgrade_with_booked_evidence(url, REVISION, tmp_path / "wrong-adapter.json", [wrong_adapter])
    assert purchase_migration_rows(engine) == before

    path = tmp_path / "purchase-evidence.json"
    path.write_text(json.dumps([evidence]))
    preflight = subprocess.run(
        [sys.executable, "-m", "scripts.ops.preflight_booked_product_versions", "--evidence", str(path)],
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert preflight.returncode == 0, f"{preflight.stdout}\n{preflight.stderr}"
    assert "matched booking-time evidence (1 total)" in preflight.stdout
    assert purchase_migration_rows(engine) == before

    upgrade_with_booked_evidence(url, REVISION, path, [evidence])
    with engine.connect() as conn:
        current, bought = conn.execute(
            text("""
                SELECT current_offer.terms, booked_offer.terms FROM media_packages p
                JOIN product_versions booked_offer ON booked_offer.version_id=p.booked_version_id
                JOIN products product USING (tenant_id,product_id)
                JOIN product_versions current_offer ON current_offer.version_id=product.published_version_id
                WHERE p.media_buy_id=:buy
            """),
            {"buy": evidence["media_buy_id"]},
        ).one()
    assert bought == evidence["terms"]
    assert current["product"]["name"] == "Republished after sale"

    # Withdrawal removes the listing; its pending purchase retains a constrained
    # reference and immutable, independently readable terms.
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM products WHERE tenant_id=:t"), {"t": tenant_id})
        retained = conn.scalar(
            text(
                "SELECT v.terms FROM product_versions v JOIN media_packages p ON p.booked_version_id=v.version_id "
                "WHERE p.media_buy_id=:buy"
            ),
            {"buy": evidence["media_buy_id"]},
        )
        assert retained == bought

    with pytest.raises(DBAPIError, match="immutable"), engine.begin() as conn:
        conn.execute(text("UPDATE product_versions SET terms='{}' WHERE tenant_id=:t"), {"t": tenant_id})
    with pytest.raises(DBAPIError, match="foreign key"), engine.begin() as conn:
        conn.execute(text("DELETE FROM product_versions WHERE tenant_id=:t"), {"t": tenant_id})
