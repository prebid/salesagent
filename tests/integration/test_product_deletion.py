"""Integration tests for product deletion functionality.

MIGRATED: Uses factory-based setup via IntegrationEnv session binding.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select

from src.admin.app import create_app

app = create_app()
from src.core.database.database_session import get_db_session
from src.core.database.models import MediaBuy, Product, TenantManagementConfig
from tests.factories import PricingOptionFactory, PrincipalFactory, ProductFactory, TenantFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID, seed_default_account_for
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def client():
    """Flask test client with test configuration."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SESSION_COOKIE_PATH"] = "/"
    app.config["SESSION_COOKIE_HTTPONLY"] = False
    app.config["SESSION_COOKIE_SECURE"] = False
    with app.test_client() as client:
        yield client


@pytest.fixture
def test_tenant_and_products(integration_db):
    """Create a test tenant with products for deletion tests."""
    with IntegrationEnv() as _env:
        tenant = TenantFactory(tenant_id="test_delete", subdomain="test-delete")
        PrincipalFactory(tenant=tenant, principal_id="test_principal")
        tenant_id = tenant.tenant_id
        seed_default_account_for(_env.get_session(), tenant_id, "test_principal")

        p1 = ProductFactory(
            tenant=tenant,
            product_id="test_product_1",
            name="Test Product 1",
            format_ids=[{"agent_url": "https://test.com", "id": "display_300x250"}],
        )
        PricingOptionFactory(product=p1, pricing_model="cpm", rate=Decimal("10.00"), is_fixed=False)

        p2 = ProductFactory(
            tenant=tenant,
            product_id="test_product_2",
            name="Test Product 2",
            format_ids=[{"agent_url": "https://test.com", "id": "video_30s"}],
        )
        PricingOptionFactory(product=p2, pricing_model="cpm", rate=Decimal("15.00"), is_fixed=False)

        # Product whose format entries don't match the FormatId shape, for
        # validation testing. (This used to be a json.dumps STRING, which
        # JSONType silently coerced to {} — the invalid-format scenario never
        # actually existed on disk; the bind now rejects strings loudly.)
        p3 = ProductFactory(
            tenant=tenant,
            product_id="test_product_invalid",
            name="Test Product Invalid Format",
            format_ids=[{"format_id": "test", "type": "invalid_type"}],
        )
        PricingOptionFactory(product=p3, pricing_model="cpm", rate=Decimal("20.00"), is_fixed=False)

    yield


@pytest.fixture
def authenticated_session(client):
    """Create an authenticated session with super admin privileges."""
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["user"] = "test@example.com"
        sess["email"] = "test@example.com"
        sess["is_super_admin"] = True
        sess["role"] = "super_admin"
    yield sess


@pytest.fixture
def setup_super_admin_config(integration_db):
    """Setup super admin configuration in database."""
    with get_db_session() as session:
        session.execute(delete(TenantManagementConfig).where(TenantManagementConfig.config_key == "super_admin_emails"))

        config = TenantManagementConfig(
            config_key="super_admin_emails", config_value="test@example.com", description="Test super admin emails"
        )
        session.add(config)
        session.commit()

        yield

        session.execute(delete(TenantManagementConfig).where(TenantManagementConfig.config_key == "super_admin_emails"))
        session.commit()


@pytest.mark.requires_db
class TestProductDeletion:
    """Test suite for product deletion functionality."""

    def test_delete_product_success(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test successful product deletion."""
        tenant_id = "test_delete"
        product_id = "test_product_1"

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        assert response.status_code == 200
        data = response.get_json()
        assert data["success"] is True
        assert "Test Product 1" in data["message"]

        # Verify product is actually deleted from database
        with get_db_session() as session:
            product = session.scalars(select(Product).filter_by(tenant_id=tenant_id, product_id=product_id)).first()
            assert product is None

    def test_delete_nonexistent_product(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deletion of non-existent product returns 404."""
        tenant_id = "test_delete"
        product_id = "nonexistent_product"

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        assert response.status_code == 404
        data = response.get_json()
        assert "error" in data
        assert "not found" in data["error"].lower()

    def test_delete_product_with_active_media_buy(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deletion of product that has active media buys."""
        tenant_id = "test_delete"
        product_id = "test_product_1"

        # Create an active media buy that references this product
        with get_db_session() as session:
            media_buy = MediaBuy(
                account_id=DEFAULT_TEST_ACCOUNT_ID,
                tenant_id=tenant_id,
                media_buy_id="test_buy_1",
                principal_id="test_principal",
                order_name="Test Order",
                advertiser_name="Test Advertiser",
                status="active",
                start_date=date(2025, 1, 1),
                end_date=date(2025, 12, 31),
                raw_request={"product_ids": [product_id]},
                budget=1000.0,
            )
            session.add(media_buy)
            session.commit()

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        assert response.status_code == 400
        data = response.get_json()
        assert "error" in data
        assert "active media buy" in data["error"].lower()
        assert "test_buy_1" in data["error"]

        # Verify product still exists
        with get_db_session() as session:
            product = session.scalars(select(Product).filter_by(tenant_id=tenant_id, product_id=product_id)).first()
            assert product is not None

    def test_delete_product_with_pending_media_buy(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deletion of product that has pending media buys."""
        tenant_id = "test_delete"
        product_id = "test_product_2"

        # Create a pending media buy that references this product
        with get_db_session() as session:
            media_buy = MediaBuy(
                account_id=DEFAULT_TEST_ACCOUNT_ID,
                tenant_id=tenant_id,
                media_buy_id="test_buy_pending",
                principal_id="test_principal",
                order_name="Test Pending Order",
                advertiser_name="Test Advertiser",
                status="pending",
                start_date=date(2025, 1, 1),
                end_date=date(2025, 12, 31),
                raw_request={"product_ids": [product_id]},
                budget=500.0,
            )
            session.add(media_buy)
            session.commit()

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        assert response.status_code == 400
        data = response.get_json()
        assert "error" in data
        assert "active media buy" in data["error"].lower()

    def test_delete_product_with_completed_media_buy_allowed(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deletion of product with completed media buys is allowed."""
        tenant_id = "test_delete"
        product_id = "test_product_2"

        # Create a completed media buy that references this product
        with get_db_session() as session:
            media_buy = MediaBuy(
                account_id=DEFAULT_TEST_ACCOUNT_ID,
                tenant_id=tenant_id,
                media_buy_id="test_buy_completed",
                principal_id="test_principal",
                order_name="Test Completed Order",
                advertiser_name="Test Advertiser",
                status="completed",
                start_date=date(2025, 1, 1),
                end_date=date(2025, 12, 31),
                raw_request={"product_ids": [product_id]},
                budget=500.0,
            )
            session.add(media_buy)
            session.commit()

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        assert response.status_code == 200
        data = response.get_json()
        assert data["success"] is True

    def test_delete_product_unauthorized(self, client, test_tenant_and_products):
        """Test product deletion without authentication."""
        tenant_id = "test_delete"
        product_id = "test_product_1"

        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        # Should redirect to login (302) or return 401/403
        assert response.status_code in [302, 401, 403]

    def test_delete_product_wrong_tenant(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deletion of product from wrong tenant."""
        product_id = "test_product_1"
        wrong_tenant_id = "wrong_tenant"

        response = client.delete(f"/tenant/{wrong_tenant_id}/products/{product_id}/delete")

        assert response.status_code == 404
        data = response.get_json()
        assert "error" in data

    def test_delete_product_validation_error_handling(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test that validation errors are properly handled and reported."""
        tenant_id = "test_delete"
        product_id = "test_product_invalid"

        # This product has invalid format data that might cause validation errors
        response = client.delete(f"/tenant/{tenant_id}/products/{product_id}/delete")

        # The deletion should either succeed (if validation doesn't trigger)
        # or return a proper error message (if validation fails)
        if response.status_code == 400:
            data = response.get_json()
            assert "error" in data
            # Should have improved error message from our fix
            assert "Validation error:" in data["error"] or "Failed to delete product:" in data["error"]
        else:
            # If deletion succeeded, that's also acceptable
            assert response.status_code == 200

    def test_delete_product_with_csrf_token(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test that deletion works without CSRF token (since we removed the requirement)."""
        tenant_id = "test_delete"
        product_id = "test_product_1"

        # Test deletion without CSRF token should work now
        response = client.delete(
            f"/tenant/{tenant_id}/products/{product_id}/delete", headers={"Content-Type": "application/json"}
        )

        assert response.status_code == 200
        data = response.get_json()
        assert data["success"] is True

    def test_delete_product_database_error_handling(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test that database errors are properly handled."""
        tenant_id = "test_delete"
        product_id = "test_product_1"

        # Mock a database error in the product deletion module
        with patch("src.admin.blueprints.products.get_db_session") as mock_session:
            # Mock the context manager to raise an exception
            mock_context = mock_session.return_value.__enter__.return_value
            # SQLAlchemy 2.0 uses scalars() instead of query()
            mock_context.scalars.side_effect = Exception("Database connection failed")

            # The products page's fetch sends this header, so the app's error handler answers JSON.
            response = client.delete(
                f"/tenant/{tenant_id}/products/{product_id}/delete", headers={"Content-Type": "application/json"}
            )

            assert response.status_code == 500
            data = response.get_json()
            assert data["success"] is False
            assert data["error"].startswith("An unexpected error occurred")
            assert "Database connection failed" not in data["error"]

    def test_delete_multiple_products_different_statuses(
        self, client, test_tenant_and_products, authenticated_session, setup_super_admin_config
    ):
        """Test deleting multiple products with different media buy statuses."""
        tenant_id = "test_delete"

        # Create media buys with different statuses
        with get_db_session() as session:
            # Product 1: No media buys (should delete)
            # Product 2: Active media buy (should not delete)
            active_buy = MediaBuy(
                account_id=DEFAULT_TEST_ACCOUNT_ID,
                tenant_id=tenant_id,
                media_buy_id="active_buy",
                principal_id="test_principal",
                order_name="Test Active Order",
                advertiser_name="Test Advertiser",
                status="active",
                start_date=date(2025, 1, 1),
                end_date=date(2025, 12, 31),
                raw_request={"product_ids": ["test_product_2"]},
                budget=1000.0,
            )
            session.add(active_buy)
            session.commit()

        # Try to delete product with no media buys
        response1 = client.delete(f"/tenant/{tenant_id}/products/test_product_1/delete")
        assert response1.status_code == 200

        # Try to delete product with active media buy
        response2 = client.delete(f"/tenant/{tenant_id}/products/test_product_2/delete")
        assert response2.status_code == 400


@pytest.mark.requires_db
class TestEnvironmentFirstAuthentication:
    """Test the environment-first authentication approach we implemented."""

    def test_environment_super_admin_check(self, integration_db):
        """Test that environment variables are checked first for super admin status.

        Needs ``integration_db``: the not-admin assertion falls back to the
        database inside ``is_super_admin``; without the fixture the engine may
        be stale/unconfigured, and the swallowed OperationalError trips the
        get_db_session circuit breaker — failing the NEXT db-touching test in
        the 10-second fail-fast window.
        """
        from src.admin.utils import is_super_admin

        # Test with environment variable
        with patch.dict("os.environ", {"SUPER_ADMIN_EMAILS": "env-admin@example.com"}):
            # Should return True from environment, even if not in database
            assert is_super_admin("env-admin@example.com") is True
            assert is_super_admin("not-admin@example.com") is False

    def test_database_fallback_super_admin_check(self, integration_db, setup_super_admin_config):
        """Test that database is used as fallback when environment variables are not set."""
        from src.admin.utils import is_super_admin

        # Clear environment variables
        with patch.dict("os.environ", {"SUPER_ADMIN_EMAILS": ""}, clear=False):
            # Should fallback to database configuration
            assert is_super_admin("test@example.com") is True
            assert is_super_admin("not-admin@example.com") is False

    def test_domain_based_super_admin_environment(self, integration_db):
        """Test domain-based super admin authentication from environment.

        ``integration_db`` for the same circuit-breaker reason as
        ``test_environment_super_admin_check``.
        """
        from src.admin.utils import is_super_admin

        with patch.dict("os.environ", {"SUPER_ADMIN_DOMAINS": "example.com,admin.org"}):
            assert is_super_admin("user@example.com") is True
            assert is_super_admin("admin@admin.org") is True
            assert is_super_admin("user@other.com") is False

    def test_session_caching_optimization(self, client, test_tenant_and_products, setup_super_admin_config):
        """Test that super admin status is cached in session to avoid redundant database calls."""

        # Clear environment variables to force database check
        with patch.dict("os.environ", {"SUPER_ADMIN_EMAILS": "", "SUPER_ADMIN_DOMAINS": ""}, clear=False):
            # Mock get_format to avoid async HTTP calls to creative agents during this session caching test
            with patch("src.core.format_resolver.get_format") as mock_get_format:
                # Return a minimal Format object that won't cause issues in the template
                from src.core.schemas import Format, FormatId

                mock_get_format.return_value = Format(
                    format_id=FormatId(agent_url="https://test.example.com", id="test_format"),
                    name="Test Format",
                    is_standard=True,
                )

                with client.session_transaction() as sess:
                    sess["authenticated"] = True
                    sess["user"] = "test@example.com"
                    sess["email"] = "test@example.com"
                    # Don't set is_super_admin initially to test caching

                tenant_id = "test_delete"

                # First request should check database and cache super admin status
                response = client.get(f"/tenant/{tenant_id}/products/")  # Note trailing slash
                assert response.status_code == 200  # Should succeed

                # Verify session now has is_super_admin cached
                with client.session_transaction() as sess:
                    assert sess.get("is_super_admin") is True
