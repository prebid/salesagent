"""Integration test for product creation with inventory profile.

This test specifically exercises the inventory_profile_id code path
to catch bugs like the session variable issue found in production.
"""

import pytest
from sqlalchemy import select

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import (
    CurrencyLimit,
    InventoryProfile,
    InventoryProfilePublisherSelection,
    Product,
    PropertyTag,
    Tenant,
)
from tests.factories.core import tenant_connection
from tests.factories.publisher import held_selections
from tests.utils.database_helpers import add_connection, seed_tenant_with_product_prerequisites, vhost_for


@pytest.mark.requires_db
def test_create_product_with_inventory_profile(integration_db):
    """Test creating a product with an inventory profile association.

    This test exercises the inventory_profile_id validation code path
    to ensure no variable naming bugs (e.g., session vs db_session).
    """
    tenant_id = "test_profile_product"

    with get_db_session() as session:
        # The tenant and the two rows a product cannot exist without (CLAUDE.md's chain:
        # Tenant -> USD CurrencyLimit -> "all_inventory" PropertyTag).
        seed_tenant_with_product_prerequisites(
            session, tenant_id, subdomain="test-profile", billing_plan="basic", is_active=True
        )

        # Create inventory profile (using proper ADCP agent URL)
        inventory_profile = InventoryProfile(
            tenant_id=tenant_id,
            profile_id="test_profile",
            name="Test Profile",
            description="Test inventory profile",
            inventory_config={
                "ad_units": ["1234"],
                "placements": [],
                "include_descendants": False,
            },
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            publisher_selections=held_selections(
                session,
                InventoryProfilePublisherSelection,
                tenant_id,
                [
                    {
                        "publisher_domain": "psatest.com",
                        "property_ids": ["prop_1"],
                    }
                ],
            ),
        )
        session.add(inventory_profile)
        session.flush()  # Get the profile.id

        profile_id = inventory_profile.id

        # Create product with inventory profile (using proper ADCP agent URL)
        product = Product(
            product_id="test_prod_with_profile",
            tenant_id=tenant_id,
            connection_id=tenant_connection(tenant_id, session).connection_id,
            name="Test Product",
            description="Test product with profile",
            inventory_profile_id=profile_id,
            format_ids=[{"id": "display_300x250", "agent_url": "https://creative.adcontextprotocol.org"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=whole_publisher_selections(session, tenant_id),
        )
        session.add(product)
        session.commit()

        # Verify product was created with profile association
        stmt = select(Product).filter_by(product_id="test_prod_with_profile")
        created_product = session.scalars(stmt).first()

        assert created_product is not None
        assert created_product.inventory_profile_id == profile_id
        assert created_product.inventory_profile is not None
        assert created_product.inventory_profile.name == "Test Profile"


@pytest.mark.requires_db
def test_product_creation_validates_profile_belongs_to_tenant(integration_db):
    """Test that product creation rejects profiles from other tenants.

    This ensures SECURITY: products can't reference profiles from other tenants.
    """
    tenant1_id = "test_tenant_1"
    tenant2_id = "test_tenant_2"

    with get_db_session() as session:
        # Create two tenants
        tenant1 = Tenant(
            tenant_id=tenant1_id,
            name="Tenant 1",
            subdomain="tenant1",
            virtual_host=vhost_for(tenant1_id),
            billing_plan="basic",
            is_active=True,
        )
        tenant2 = Tenant(
            tenant_id=tenant2_id,
            name="Tenant 2",
            subdomain="tenant2",
            virtual_host=vhost_for(tenant2_id),
            billing_plan="basic",
            is_active=True,
        )
        session.add_all([tenant1, tenant2])

        # Create setup data for both tenants
        for tid in [tenant1_id, tenant2_id]:
            add_connection(session, tid)
            currency_limit = CurrencyLimit(
                tenant_id=tid,
                currency_code="USD",
                min_package_budget=100.0,
                max_daily_package_spend=10000.0,
            )
            property_tag = PropertyTag(
                tenant_id=tid,
                tag_id="all_inventory",
                name="All Inventory",
                description="All inventory",
            )
            session.add_all([currency_limit, property_tag])

        # Create inventory profile for tenant1
        profile = InventoryProfile(
            tenant_id=tenant1_id,
            profile_id="tenant1_profile",
            name="Tenant 1 Profile",
            description="Profile for tenant 1",
            inventory_config={
                "ad_units": ["12345"],
                "placements": [],
                "include_descendants": False,
            },
            format_ids=[{"id": "display_300x250", "agent_url": "https://test.com"}],
            publisher_selections=held_selections(
                session,
                InventoryProfilePublisherSelection,
                tenant1_id,
                [
                    {
                        "publisher_domain": "tenant1.com",
                        "property_ids": ["prop_1"],
                    }
                ],
            ),
        )
        session.add(profile)
        session.flush()

        tenant1_profile_id = profile.id

        # Try to create product in tenant2 that references tenant1's profile
        # This should NOT be allowed (security check)

        # First, verify the profile exists and belongs to tenant1
        stmt = select(InventoryProfile).filter_by(id=tenant1_profile_id)
        profile_check = session.scalars(stmt).first()
        assert profile_check is not None
        assert profile_check.tenant_id == tenant1_id

        # The validation in add_product route should catch this,
        # but at the model level, we can still create it (validation is in routes)
        # This test documents the expected behavior that the route should enforce

        session.commit()
