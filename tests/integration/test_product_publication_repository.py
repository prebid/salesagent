"""RFC #2529 §3: catalog publications retain immutable terms and connection documents.

This grades the repository/storage contract, not buyer acceptance or approval replay.
Those consumers bind packages to a version in the downstream adapter change.
"""

from copy import deepcopy
from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError

from src.core.database.models import Product, ProductVersion
from src.core.database.repositories.product import ProductRepository
from tests.factories import AdapterConfigFactory, PricingOptionFactory, ProductFactory, TenantFactory
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_catalog_edit_and_withdrawal_leave_the_previous_publication_readable(integration_db):
    with IntegrationEnv() as env:
        tenant = TenantFactory()
        first = AdapterConfigFactory(tenant=tenant, connection_id="first-owner", adapter_type="mock")
        second = AdapterConfigFactory(tenant=tenant, connection_id="second-owner", adapter_type="mock")
        product = ProductFactory(tenant=tenant, name="Original publication")
        price = PricingOptionFactory(product=product, rate=Decimal("5.25"))
        session = env.get_session()
        products = ProductRepository(session, tenant.tenant_id)
        products.set_connection_config(product, first.connection_id, {"daily_impressions": 1250})
        products.set_connection_config(
            product, second.connection_id, {"daily_impressions": 2500, "auto_create_enabled": False}
        )
        session.commit()
        session.expire_all()

        original_id = product.published_version_id
        original = env.get_one(ProductVersion, version_id=original_id)
        original_terms = deepcopy(original.terms)
        assert original.tenant_id == tenant.tenant_id
        assert original.product_id == product.product_id
        assert original_terms.product["name"] == "Original publication"
        assert Decimal(str(original_terms.pricing_options[0]["rate"])) == Decimal("5.25")
        assert set(original_terms.connections) == {first.connection_id, second.connection_id}
        assert {key: value.adapter_key for key, value in original_terms.connections.items()} == {
            first.connection_id: "mock",
            second.connection_id: "mock",
        }
        assert original_terms.connections[first.connection_id].document["daily_impressions"] == 1250
        assert original_terms.connections[first.connection_id].review is False
        assert original_terms.connections[second.connection_id].document["daily_impressions"] == 2500
        assert original_terms.connections[second.connection_id].review is True
        assert {key: value.document for key, value in original_terms.connections.items()} == {
            membership.connection_id: membership.config_document for membership in product.connection_memberships
        }

        product.name = "Revised publication"
        price.rate = Decimal("8.75")
        products.set_connection_config(product, first.connection_id, {"daily_impressions": 9000})
        session.commit()
        session.expire_all()

        revised_id = product.published_version_id
        assert revised_id != original_id
        revised = env.get_one(ProductVersion, version_id=revised_id)
        assert revised.product_id == product.product_id
        assert revised.terms.product["name"] == "Revised publication"
        assert Decimal(str(revised.terms.pricing_options[0]["rate"])) == Decimal("8.75")
        assert revised.terms.connections[first.connection_id].document["daily_impressions"] == 9000
        assert revised.terms.connections[second.connection_id] == original_terms.connections[second.connection_id]
        assert env.get_one(ProductVersion, version_id=original_id).terms == original_terms

        product_id = product.product_id
        session.delete(product)
        session.commit()
        session.expire_all()
        assert env.query(Product, tenant_id=tenant.tenant_id, product_id=product_id) == []
        assert env.get_one(ProductVersion, version_id=original_id).terms == original_terms
        assert env.get_one(ProductVersion, version_id=revised_id).terms.product["name"] == "Revised publication"


def test_rolled_back_catalog_edit_does_not_replace_the_current_publication(integration_db):
    with IntegrationEnv() as env:
        product = ProductFactory(name="Committed offer")
        PricingOptionFactory(product=product)
        session = env.get_session()
        session.commit()
        session.expire_all()
        original_id = product.published_version_id
        original_terms = deepcopy(env.get_one(ProductVersion, version_id=original_id).terms)
        version_ids = {row.version_id for row in env.query(ProductVersion, tenant_id=product.tenant_id)}

        product.name = "Uncommitted offer"
        session.flush()
        session.rollback()
        session.expire_all()

        assert product.name == "Committed offer"
        assert product.published_version_id == original_id
        assert env.get_one(ProductVersion, version_id=original_id).terms == original_terms
        assert {row.version_id for row in env.query(ProductVersion, tenant_id=product.tenant_id)} == version_ids


def test_published_terms_cannot_be_overwritten(integration_db):
    with IntegrationEnv() as env:
        product = ProductFactory(name="Immutable offer")
        session = env.get_session()
        session.commit()
        session.expire_all()
        version_id = product.published_version_id
        version = env.get_one(ProductVersion, version_id=version_id)
        original_terms = deepcopy(version.terms)
        version.terms = version.terms.model_copy(update={"product": {**version.terms.product, "name": "Replacement"}})
        with pytest.raises(DBAPIError, match="immutable"):
            session.commit()
        session.rollback()
        session.expire_all()
        assert env.get_one(ProductVersion, version_id=version_id).terms == original_terms


def test_a_product_cannot_attach_another_tenants_connection(integration_db):
    with IntegrationEnv() as env:
        product = ProductFactory()
        foreign = AdapterConfigFactory(tenant=TenantFactory(), connection_id="foreign-owner", adapter_type="mock")
        session = env.get_session()
        products = ProductRepository(session, product.tenant_id)
        with pytest.raises(ValueError, match="connection is unavailable in this tenant"):
            products.add_connection(product.product_id, foreign.connection_id)
        session.commit()
        session.expire_all()
        assert product.connection_memberships == []
        published = env.get_one(ProductVersion, version_id=product.published_version_id)
        assert published.terms.connections == {}
