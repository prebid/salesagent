"""Integration tests for cross-principal data isolation security.

CRITICAL SECURITY TESTS: These tests verify that principals (advertisers) cannot
access or modify each other's data within the same tenant.

Tests cover:
1. sync_creatives - Cannot modify another principal's creatives
2. list_creatives - Cannot see another principal's creatives
3. update_media_buy - Cannot modify another principal's media buys
4. get_media_buy_delivery - Cannot see another principal's media buy delivery data
"""

from datetime import date, timedelta

import pytest

from src.core.database.database_session import get_db_session
from src.core.database.models import Creative as DBCreative
from src.core.database.models import MediaBuy, Principal
from src.core.exceptions import AdCPMediaBuyNotFoundError
from src.core.schemas import ListCreativesResponse, UpdateMediaBuyRequest
from src.core.schemas.creative import ListCreativesRequest
from tests.factories import stamp_format_identity
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID, seed_default_account
from tests.factories.principal import PrincipalFactory, plaintext_token_for
from tests.integration.media_buy_helpers import make_media_buy_identity
from tests.utils.database_helpers import bind_factories_to_session, create_tenant_with_timestamps

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class TestCrossPrincipalSecurity:
    """Integration tests for cross-principal data isolation."""

    @pytest.fixture(autouse=True)
    def setup_test_data(self, integration_db):
        """Create test tenant with multiple principals and their data."""
        with get_db_session() as session:
            # Create test tenant
            tenant = create_tenant_with_timestamps(
                tenant_id="security_test_tenant",
                name="Security Test Tenant",
                subdomain="security-test",
                is_active=True,
                ad_server="mock",
                enable_axe_signals=True,
                authorized_emails=[],
                authorized_domains=[],
                auto_approve_format_ids=["display_300x250"],
                human_review_required=False,
            )
            session.add(tenant)

            # Create two different principals (advertisers)
            principal_a = Principal.with_token(
                plaintext_token_for("advertiser_a"),
                tenant_id="security_test_tenant",
                principal_id="advertiser_a",
                name="Advertiser A",
                platform_mappings={"mock": {"id": "advertiser_a"}},
            )
            principal_b = Principal.with_token(
                plaintext_token_for("advertiser_b"),
                tenant_id="security_test_tenant",
                principal_id="advertiser_b",
                name="Advertiser B",
                platform_mappings={"mock": {"id": "advertiser_b"}},
            )
            session.add_all([principal_a, principal_b])

            # Commit principals before creating dependent data (FK constraint)
            session.commit()

            # Give both principals access to the same account so only buy ownership separates them.
            with bind_factories_to_session(session):
                for principal_id in ("advertiser_a", "advertiser_b"):
                    seed_default_account("security_test_tenant", principal_id)

            # Create creative owned by Advertiser A
            creative_a = DBCreative(
                tenant_id="security_test_tenant",
                creative_id="creative_owned_by_a",
                principal_id="advertiser_a",
                name="Advertiser A Creative",
                status="approved",
                data={
                    "url": "https://example.com/creative_a.jpg",
                    "width": 300,
                    "height": 250,
                },
            )
            stamp_format_identity(
                creative_a, format_id="display_300x250", agent_url="https://creative.adcontextprotocol.org/"
            )
            session.add(creative_a)

            # Create media buy owned by Advertiser A
            media_buy_a = MediaBuy(
                tenant_id="security_test_tenant",
                media_buy_id="media_buy_a",
                account_id=DEFAULT_TEST_ACCOUNT_ID,
                principal_id="advertiser_a",
                order_name="Security Test Order A",
                advertiser_name="Advertiser A",
                start_date=date.today(),
                end_date=date.today() + timedelta(days=30),
                budget=1000.0,
                currency="USD",
                status="active",
                raw_request={
                    "packages": [],
                    "budget": {"total": 1000.0, "currency": "USD"},
                },
            )
            session.add(media_buy_a)

            session.commit()

        # CRITICAL: Clear session identity map to prevent "closed transaction" errors
        # The fixture created objects that are now in SQLAlchemy's identity map.
        # When _sync_creatives_impl queries for these objects in a begin_nested() savepoint,
        # SQLAlchemy returns the cached objects which are bound to the closed fixture transaction.
        # Solution: Get a fresh session and call expire_all() to mark all cached objects as stale.
        from src.core.database.database_session import get_scoped_session

        scoped = get_scoped_session()
        scoped.remove()  # Clear thread-local session registry

        # Now force a new session and expire everything
        session = scoped()
        session.expire_all()  # Mark all objects in identity map as stale
        session.close()
        scoped.remove()  # Clean up again

    def test_list_creatives_cannot_see_other_principals_creatives(self):
        """Test that list_creatives only returns the authenticated principal's creatives.

        SECURITY: Principal B should NOT see Principal A's creatives.
        """
        from src.core.tools.creatives.listing import _list_creatives_impl

        identity_b = PrincipalFactory.make_identity(
            principal_id="advertiser_b",
            tenant_id="security_test_tenant",
            tenant={"tenant_id": "security_test_tenant"},
        )

        response = _list_creatives_impl(req=ListCreativesRequest(), identity=identity_b)

        assert isinstance(response, ListCreativesResponse)

        # Principal B should see ZERO creatives (they don't own any)
        assert len(response.creatives) == 0, "Principal B should not see Principal A's creative!"
        assert response.query_summary.total_matching == 0

    def test_update_media_buy_cannot_modify_other_principals_media_buy(self):
        """Test that update_media_buy rejects attempts to modify another principal's media buy.

        SECURITY: Principal B should NOT be able to update Principal A's media buy.
        """

        from src.core.tools.media_buy_update import _update_media_buy_impl

        identity_b = make_media_buy_identity("advertiser_b", "security_test_tenant")

        # Principal B tries to update Principal A's media buy
        # _verify_principal answers as if the buy were absent: L1/security.mdx (3.2.7)
        # forbids a body that distinguishes "unauthorized" from "not found".
        with pytest.raises(AdCPMediaBuyNotFoundError):
            req = UpdateMediaBuyRequest(
                account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
                idempotency_key="test-idem-key-0001",
                media_buy_id="media_buy_a",  # Owned by Principal A!
            )
            _update_media_buy_impl(req=req, identity=identity_b)

        # Verify media buy was NOT modified
        with get_db_session() as session:
            from sqlalchemy import select

            stmt = select(MediaBuy).filter_by(tenant_id="security_test_tenant", media_buy_id="media_buy_a")
            media_buy = session.scalars(stmt).first()

            assert media_buy.principal_id == "advertiser_a", "Media buy ownership changed!"

    def test_get_media_buy_delivery_cannot_see_other_principals_data(self):
        """Test that get_media_buy_delivery only returns data for owned media buys.

        SECURITY: Principal B should NOT see Principal A's media buy delivery data.
        """
        from src.core.schemas import GetMediaBuyDeliveryRequest
        from src.core.tools.media_buy_delivery import _get_media_buy_delivery_impl

        identity_b = PrincipalFactory.make_identity(
            principal_id="advertiser_b",
            tenant_id="security_test_tenant",
            tenant={"tenant_id": "security_test_tenant"},
        )

        request = GetMediaBuyDeliveryRequest(
            media_buy_ids=["media_buy_a"],  # Owned by Principal A!
        )

        response = _get_media_buy_delivery_impl(req=request, identity=identity_b)

        # Principal B should NOT see Principal A's media buy
        assert len(response.media_buy_deliveries) == 0, "Principal B should not see Principal A's delivery data!"

    def test_cross_tenant_isolation_also_enforced(self):
        """Test that principals from different tenants are isolated.

        SECURITY: Even if a principal somehow gets another tenant's data ID,
        they should not be able to access it.
        """
        # Create a second tenant with its own principal and creative
        with get_db_session() as session:
            tenant2 = create_tenant_with_timestamps(
                tenant_id="second_tenant",
                name="Second Tenant",
                subdomain="second-tenant",
                is_active=True,
                ad_server="mock",
            )
            session.add(tenant2)

            principal_c = Principal.with_token(
                plaintext_token_for("advertiser_c"),
                tenant_id="second_tenant",
                principal_id="advertiser_c",
                name="Advertiser C",
                platform_mappings={"mock": {"id": "advertiser_c"}},
            )
            session.add(principal_c)
            session.commit()

            creative_c = DBCreative(
                tenant_id="second_tenant",
                creative_id="creative_owned_by_c",
                principal_id="advertiser_c",
                name="Advertiser C Creative",
                status="approved",
                data={"url": "https://example.com/creative_c.jpg", "width": 300, "height": 250},
            )
            stamp_format_identity(
                creative_c, format_id="display_300x250", agent_url="https://creative.adcontextprotocol.org/"
            )
            session.add(creative_c)
            session.commit()

        # Clear session identity map (same as main fixture)
        from src.core.database.database_session import get_scoped_session

        scoped = get_scoped_session()
        scoped.remove()
        session = scoped()
        session.expire_all()
        session.close()
        scoped.remove()

        # Principal A (from first tenant) tries to access creative from second tenant
        from src.core.tools.creatives.listing import _list_creatives_impl

        identity_a = PrincipalFactory.make_identity(
            principal_id="advertiser_a",
            tenant_id="security_test_tenant",
            tenant={"tenant_id": "security_test_tenant"},
        )

        response = _list_creatives_impl(req=ListCreativesRequest(), identity=identity_a)

        # Should only see their own creative, not creative_c from other tenant
        creative_ids = [c.creative_id for c in response.creatives]
        assert "creative_owned_by_a" in creative_ids or len(creative_ids) == 0
        assert "creative_owned_by_c" not in creative_ids, "Cross-tenant data leakage!"
