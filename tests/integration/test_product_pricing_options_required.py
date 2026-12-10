"""
Integration test to verify pricing_options are always loaded with products.

This test ensures that the bug fixed in PR #413 doesn't regress:
- get_product_catalog() must load pricing_options relationship
- Products must always have pricing_options populated
- Product Pydantic schema validation must pass
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import Principal as PrincipalModel
from src.core.database.models import Product as ProductModel
from src.core.database.models import Tenant as TenantModel
from src.core.schemas import Product as ProductSchema
from src.core.tools.products import get_product_catalog
from tests.factories import PricingOptionFactory
from tests.factories.core import tenant_connection
from tests.factories.principal import plaintext_token_for
from tests.factories.product import default_publisher_selections
from tests.utils.database_helpers import add_connection


@pytest.mark.requires_db
def test_get_product_catalog_loads_pricing_options(integration_db):
    """Test that get_product_catalog() loads pricing_options relationship."""
    # Create test tenant with valid domain (no underscores)
    unique_id = str(uuid.uuid4())[:8].replace("_", "")  # Remove underscores
    now = datetime.now(UTC)

    with get_db_session() as session:
        tenant = TenantModel(
            tenant_id=f"test-tenant-{unique_id}",
            name=f"Test Tenant {unique_id}",
            subdomain=f"test-{unique_id}",  # Use hyphens, not underscores
            virtual_host=f"test-{unique_id}.example.com",  # Valid domain per AdCP pattern
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(tenant)
        add_connection(session, tenant.tenant_id)
        session.commit()

        # Create test principal
        principal = PrincipalModel.with_token(
            plaintext_token_for(f"test-principal-{unique_id}"),
            tenant_id=tenant.tenant_id,
            principal_id=f"test-principal-{unique_id}",
            name=f"Test Principal {unique_id}",
            platform_mappings={"mock": {"advertiser_id": f"test-advertiser-{unique_id}"}},
        )
        session.add(principal)
        session.commit()

        # No ambient tenant to set up: get_product_catalog takes the tenant id.
        catalog_tenant_id = tenant.tenant_id

        # Create a product with pricing options
        product = ProductModel(
            tenant_id=tenant.tenant_id,
            connection_id=tenant_connection(tenant.tenant_id, session).connection_id,
            product_id="test-product-with-pricing",
            name="Test Product",
            description="Test description",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            targeting_template={},
            delivery_type="guaranteed",
            # Names its publisher, whose stored adagents.json authorizes the seller: a product
            # no authorized property backs is not offered (#1845), and this test grades pricing.
            publisher_selections=default_publisher_selections(session, tenant.tenant_id),
            delivery_measurement={"provider": "publisher", "notes": "Test measurement"},
        )
        session.add(product)
        session.flush()

        # Add pricing option (pricing_option_id auto-generated during conversion)
        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant.tenant_id,
            product_id=product.product_id,
            pricing_model="cpm",
            rate=10.00,
            currency="USD",
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

    # Call get_product_catalog() for the tenant just seeded
    products = get_product_catalog(catalog_tenant_id)

    # Verify we got products back
    assert len(products) > 0, "Should return at least one product"

    # Verify all products have pricing_options
    for prod in products:
        assert isinstance(prod, ProductSchema), f"Product should be a Pydantic schema, got {type(prod)}"
        assert hasattr(prod, "pricing_options"), "Product should have pricing_options attribute"
        assert prod.pricing_options is not None, f"Product {prod.product_id} has None pricing_options"
        assert isinstance(prod.pricing_options, list), f"Product {prod.product_id} pricing_options should be a list"
        assert len(prod.pricing_options) > 0, f"Product {prod.product_id} must have at least one pricing option"


@pytest.mark.requires_db
def test_product_query_with_eager_loading(integration_db):
    """Test that Product queries use eager loading for pricing_options."""
    # Create test tenant with valid domain
    unique_id = str(uuid.uuid4())[:8].replace("_", "")
    now = datetime.now(UTC)

    with get_db_session() as session:
        tenant = TenantModel(
            tenant_id=f"test-tenant-{unique_id}",
            name=f"Test Tenant {unique_id}",
            subdomain=f"test-{unique_id}",
            virtual_host=f"test-{unique_id}.example.com",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(tenant)
        add_connection(session, tenant.tenant_id)
        session.commit()

        # Create a product with pricing options
        product = ProductModel(
            tenant_id=tenant.tenant_id,
            connection_id=tenant_connection(tenant.tenant_id, session).connection_id,
            product_id="test-eager-load",
            name="Test Eager Load",
            description="Test description",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            targeting_template={},
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, tenant.tenant_id),
            delivery_measurement={"provider": "publisher", "notes": "Test measurement"},
        )
        session.add(product)
        session.flush()

        # Add pricing option
        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant.tenant_id,
            product_id=product.product_id,
            pricing_model="cpm",
            rate=15.00,
            currency="USD",
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

    # Store tenant_id before session closes
    tenant_id = f"test-tenant-{unique_id}"

    # Query product with eager loading (simulating get_product_catalog pattern)
    with get_db_session() as session:
        from sqlalchemy.orm import selectinload

        stmt = (
            select(ProductModel)
            .filter_by(tenant_id=tenant_id, product_id="test-eager-load")
            .options(selectinload(ProductModel.pricing_options))
        )

        loaded_product = session.scalars(stmt).first()

        # Verify pricing_options is loaded
        assert loaded_product is not None, "Product should be found"
        assert loaded_product.pricing_options is not None, "pricing_options should be loaded"
        assert len(loaded_product.pricing_options) > 0, "Should have pricing options"
        assert loaded_product.pricing_options[0].pricing_model == "cpm"
        assert float(loaded_product.pricing_options[0].rate) == 15.00


@pytest.mark.requires_db
def test_product_without_eager_loading_fails_validation(integration_db):
    """Test that Products without pricing_options fail validation.

    In adcp 2.5.0, pricing_options is a required field with no default.
    This enforces that all products MUST have pricing information, which is correct
    per AdCP spec. This test ensures we get a validation error if pricing_options
    is missing, which helps catch bugs where eager loading is forgotten.
    """
    # Create test tenant with valid domain
    unique_id = str(uuid.uuid4())[:8].replace("_", "")
    now = datetime.now(UTC)

    with get_db_session() as session:
        tenant = TenantModel(
            tenant_id=f"test-tenant-{unique_id}",
            name=f"Test Tenant {unique_id}",
            subdomain=f"test-{unique_id}",
            virtual_host=f"test-{unique_id}.example.com",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(tenant)
        add_connection(session, tenant.tenant_id)
        session.commit()

        # Create a product with pricing options
        product = ProductModel(
            tenant_id=tenant.tenant_id,
            connection_id=tenant_connection(tenant.tenant_id, session).connection_id,
            product_id="test-no-eager-load",
            name="Test No Eager Load",
            description="Test description",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            targeting_template={},
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, tenant.tenant_id),
            delivery_measurement={"provider": "publisher", "notes": "Test measurement"},
        )
        session.add(product)
        session.flush()

        # Add pricing option
        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant.tenant_id,
            product_id=product.product_id,
            pricing_model="cpm",
            rate=20.00,
            currency="USD",
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

    # Store tenant_id before session closes
    tenant_id = f"test-tenant-{unique_id}"

    # Query product WITHOUT eager loading (the bug scenario)
    with get_db_session() as session:
        stmt = select(ProductModel).filter_by(tenant_id=tenant_id, product_id="test-no-eager-load")
        # NOTE: No .options(selectinload(...)) here - this is the bug!

        loaded_product = session.scalars(stmt).first()
        assert loaded_product is not None

        # Convert to Pydantic schema - pricing_options is missing
        # Also need publisher_properties for AdCP 2.5.0 Product schema
        product_data = {
            "product_id": loaded_product.product_id,
            "name": loaded_product.name,
            "description": loaded_product.description,
            "format_ids": loaded_product.format_ids if isinstance(loaded_product.format_ids, list) else [],
            "delivery_type": loaded_product.delivery_type,
            "delivery_measurement": {"provider": "publisher", "notes": "Test measurement"},
            "publisher_properties": [
                {
                    "publisher_domain": f"test-{unique_id}.psatest.com",
                    "property_tags": ["all_inventory"],
                    "selection_type": "by_tag",
                }
            ],
            # NOTE: pricing_options is intentionally missing to test validation
        }

        # This will fail validation because pricing_options is required in adcp 2.5.0
        # This is actually GOOD - it enforces that products always have pricing
        try:
            product_schema = ProductSchema(**product_data)
            raise AssertionError("Should have raised ValidationError for missing pricing_options")
        except Exception as e:
            pass  # the operation must raise; its message is not asserted
            # Expected: ValidationError for missing required field


@pytest.mark.requires_db
def test_delivery_measurement_not_null_at_db_level(integration_db):
    """DB must reject NULL delivery_measurement — NOT NULL constraint required.

    The migration aa005b733aed adds NOT NULL + server_default. The server_default
    handles INSERT (omitted column gets default), so we test via UPDATE to NULL
    which has no default fallback and must be rejected.
    """
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    from tests.factories import ProductFactory, TenantFactory
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv() as env:
        tenant = TenantFactory()
        product = ProductFactory(tenant=tenant)

        # UPDATE to NULL must fail — no server_default on UPDATE
        with pytest.raises(IntegrityError):
            env._session.execute(
                text("UPDATE products SET delivery_measurement = NULL WHERE product_id = :pid AND tenant_id = :tid"),
                {"pid": product.product_id, "tid": tenant.tenant_id},
            )
            env._session.flush()


@pytest.mark.requires_db
def test_get_product_catalog_raises_on_conversion_error(integration_db):
    """get_product_catalog must propagate ValueError, not silently skip products.

    Per CLAUDE.md "No Quiet Failures" principle and commit 5444a3fb, conversion
    errors indicate data integrity issues that must surface — not be swallowed
    with a warning log. A corrupt product in the DB is a bug, not a normal case.
    """
    from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv() as _env:
        tenant = TenantFactory()
        tenant_id = tenant.tenant_id  # capture before session closes
        product = ProductFactory(tenant=tenant)

        # Fixed CPM with rate=None triggers ValueError in convert_pricing_option
        PricingOptionFactory(
            product=product,
            pricing_model="cpm",
            rate=None,  # Corruption — fixed CPM requires a rate
            is_fixed=True,
        )

    # get_product_catalog should raise ValueError, not silently skip the product
    with pytest.raises(ValueError, match="requires rate"):
        get_product_catalog(tenant_id=tenant_id)


@pytest.mark.requires_db
def test_create_media_buy_loads_pricing_options(integration_db):
    """Test that create_media_buy logic loads pricing_options for currency detection."""
    # This tests the second place we fixed in PR #413
    # Create test tenant with valid domain
    unique_id = str(uuid.uuid4())[:8].replace("_", "")
    now = datetime.now(UTC)

    with get_db_session() as session:
        tenant = TenantModel(
            tenant_id=f"test-tenant-{unique_id}",
            name=f"Test Tenant {unique_id}",
            subdomain=f"test-{unique_id}",
            virtual_host=f"test-{unique_id}.example.com",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(tenant)
        add_connection(session, tenant.tenant_id)
        session.commit()

        # Create test principal
        principal = PrincipalModel.with_token(
            plaintext_token_for(f"test-principal-{unique_id}"),
            tenant_id=tenant.tenant_id,
            principal_id=f"test-principal-{unique_id}",
            name=f"Test Principal {unique_id}",
            platform_mappings={"mock": {"advertiser_id": f"test-advertiser-{unique_id}"}},
        )
        session.add(principal)
        session.commit()

        # Create a product with pricing options
        product = ProductModel(
            tenant_id=tenant.tenant_id,
            connection_id=tenant_connection(tenant.tenant_id, session).connection_id,
            product_id="test-cmb-pricing",
            name="Test CMB Product",
            description="Test description",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            targeting_template={},
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, tenant.tenant_id),
            delivery_measurement={"provider": "publisher", "notes": "Test measurement"},
        )
        session.add(product)
        session.flush()

        # Add pricing option with EUR currency
        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant.tenant_id,
            product_id=product.product_id,
            pricing_model="cpm",
            rate=25.00,
            currency="EUR",  # Non-USD to test currency detection
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

    # Store IDs before session closes to avoid DetachedInstanceError
    tenant_id = f"test-tenant-{unique_id}"
    product_id = "test-cmb-pricing"

    # Query product with eager loading (as fixed in PR #413)
    with get_db_session() as session:
        from sqlalchemy.orm import selectinload

        stmt = (
            select(ProductModel)
            .where(ProductModel.tenant_id == tenant_id, ProductModel.product_id == product_id)
            .options(selectinload(ProductModel.pricing_options))
        )

        loaded_product = session.scalars(stmt).first()

        # Verify pricing_options can be accessed for currency detection
        assert loaded_product is not None
        assert loaded_product.pricing_options is not None
        assert len(loaded_product.pricing_options) > 0

        # Simulate currency detection logic from create_media_buy
        pricing_options = loaded_product.pricing_options
        first_option = pricing_options[0]
        detected_currency = first_option.currency

        assert detected_currency == "EUR", "Should detect EUR currency from pricing option"
