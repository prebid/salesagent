"""Integration test for product principal access control.

Tests that products with allowed_principal_ids are correctly filtered
in the get_products flow.
"""

import pytest
from sqlalchemy import select

from src.core.database.database_session import get_db_session
from src.core.database.models import (
    Principal,
    Product,
    Tenant,
)
from src.core.helpers.adapter_helpers import seller_adapter_classes
from src.core.product_conversion import convert_product_model_to_schema
from tests.factories import PricingOptionFactory
from tests.factories.core import tenant_connection
from tests.factories.principal import plaintext_token_for
from tests.factories.product import ONE_AUTHORIZED_PROPERTY, default_publisher_selections
from tests.utils.database_helpers import add_connection, seed_tenant_with_product_prerequisites, vhost_for


@pytest.mark.requires_db
def test_product_stores_and_retrieves_allowed_principal_ids(integration_db):
    """Test that allowed_principal_ids is correctly stored and retrieved from database."""
    tenant_id = "test_principal_access"

    with get_db_session() as session:
        # The tenant and the two rows a product cannot exist without (CLAUDE.md's chain:
        # Tenant -> USD CurrencyLimit -> "all_inventory" PropertyTag).
        seed_tenant_with_product_prerequisites(
            session, tenant_id, subdomain="test-principal", billing_plan="basic", is_active=True
        )

        # Create a product with allowed_principal_ids
        product = Product(
            product_id="restricted_product",
            tenant_id=tenant_id,
            connection_id=tenant_connection(tenant_id, session).connection_id,
            name="Restricted Product",
            description="Only visible to specific principals",
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=default_publisher_selections(session, tenant_id),
            allowed_principal_ids=["principal_1", "principal_2"],
        )
        session.add(product)
        session.commit()

        # Retrieve and verify
        stmt = select(Product).filter_by(product_id="restricted_product")
        retrieved_product = session.scalars(stmt).first()

        assert retrieved_product is not None
        assert retrieved_product.allowed_principal_ids == ["principal_1", "principal_2"]


@pytest.mark.requires_db
def test_product_with_null_allowed_principal_ids(integration_db):
    """Test that products with null allowed_principal_ids work correctly."""
    tenant_id = "test_null_principal"

    with get_db_session() as session:
        seed_tenant_with_product_prerequisites(
            session, tenant_id, subdomain="test-null-principal", billing_plan="basic", is_active=True
        )

        # Create a product without allowed_principal_ids (visible to all)
        product = Product(
            product_id="public_product",
            tenant_id=tenant_id,
            connection_id=tenant_connection(tenant_id, session).connection_id,
            name="Public Product",
            description="Visible to all principals",
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=default_publisher_selections(session, tenant_id),
            # allowed_principal_ids not set - should be None
        )
        session.add(product)
        session.commit()

        # Retrieve and verify
        stmt = select(Product).filter_by(product_id="public_product")
        retrieved_product = session.scalars(stmt).first()

        assert retrieved_product is not None
        assert retrieved_product.allowed_principal_ids is None


@pytest.mark.requires_db
def test_convert_product_includes_allowed_principal_ids(integration_db):
    """Test that convert_product_model_to_schema includes allowed_principal_ids."""
    tenant_id = "test_convert_principal"

    with get_db_session() as session:
        seed_tenant_with_product_prerequisites(
            session, tenant_id, subdomain="test-convert", billing_plan="basic", is_active=True
        )

        # Create product with restrictions
        product_model = Product(
            product_id="convert_test_product",
            tenant_id=tenant_id,
            connection_id=tenant_connection(tenant_id, session).connection_id,
            name="Convert Test Product",
            description="Test conversion",
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=default_publisher_selections(session, tenant_id),
            allowed_principal_ids=["allowed_principal"],
        )
        session.add(product_model)

        # Create pricing option (required for valid products)
        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant_id,
            product_id="convert_test_product",
            pricing_model="cpm",
            rate=10.0,
            currency="USD",
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

        # Refresh to load relationships
        session.refresh(product_model)

        # Convert to schema
        product_schema = convert_product_model_to_schema(
            product_model,
            adapter_class=seller_adapter_classes(tenant_id, session=session)[product_model.connection_id],
            publisher_properties=product_model.resolve_publisher_properties(ONE_AUTHORIZED_PROPERTY),
        )

        # Verify allowed_principal_ids is included
        assert product_schema.allowed_principal_ids == ["allowed_principal"]


@pytest.mark.requires_db
def test_allowed_principal_ids_excluded_from_serialization(integration_db):
    """Test that allowed_principal_ids is excluded from API serialization."""
    tenant_id = "test_serialize_principal"

    with get_db_session() as session:
        seed_tenant_with_product_prerequisites(
            session, tenant_id, subdomain="test-serialize", billing_plan="basic", is_active=True
        )

        # Create product with restrictions
        product_model = Product(
            product_id="serialize_test_product",
            tenant_id=tenant_id,
            connection_id=tenant_connection(tenant_id, session).connection_id,
            name="Serialize Test Product",
            description="Test serialization",
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=default_publisher_selections(session, tenant_id),
            allowed_principal_ids=["secret_principal"],
        )
        session.add(product_model)

        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant_id,
            product_id="serialize_test_product",
            pricing_model="cpm",
            rate=10.0,
            currency="USD",
            is_fixed=True,
        )
        session.add(pricing_option)
        session.commit()

        session.refresh(product_model)

        # Convert to schema and serialize
        product_schema = convert_product_model_to_schema(
            product_model,
            adapter_class=seller_adapter_classes(tenant_id, session=session)[product_model.connection_id],
            publisher_properties=product_model.resolve_publisher_properties(ONE_AUTHORIZED_PROPERTY),
        )
        serialized = product_schema.model_dump()

        # allowed_principal_ids should NOT be in serialized output
        assert "allowed_principal_ids" not in serialized
        # But it should still be accessible on the object
        assert product_schema.allowed_principal_ids == ["secret_principal"]


@pytest.mark.requires_db
def test_principal_model_exists_for_access_control(integration_db):
    """Test that Principal model can be created and used for access control."""
    tenant_id = "test_principal_model"

    with get_db_session() as session:
        # Create tenant
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Test Tenant",
            subdomain="test-principal-model",
            virtual_host=vhost_for(tenant_id),
            billing_plan="basic",
            is_active=True,
        )
        session.add(tenant)
        add_connection(session, tenant_id)

        # Create principals (with required fields)
        # platform_mappings must have at least one platform (google_ad_manager, kevel, or mock)
        principal1 = Principal.with_token(
            plaintext_token_for("adv_001"),
            principal_id="adv_001",
            tenant_id=tenant_id,
            name="Advertiser One",
            platform_mappings={"mock": {"advertiser_id": "mock_adv_001"}},
        )
        principal2 = Principal.with_token(
            plaintext_token_for("adv_002"),
            principal_id="adv_002",
            tenant_id=tenant_id,
            name="Advertiser Two",
            platform_mappings={"mock": {"advertiser_id": "mock_adv_002"}},
        )
        session.add_all([principal1, principal2])
        session.commit()

        # Query principals
        stmt = select(Principal).filter_by(tenant_id=tenant_id).order_by(Principal.name)
        principals = session.scalars(stmt).all()

        assert len(principals) == 2
        assert principals[0].name == "Advertiser One"
        assert principals[1].name == "Advertiser Two"
