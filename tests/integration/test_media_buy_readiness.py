"""Tests for MediaBuyReadinessService."""

from datetime import UTC, datetime, timedelta

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

from sqlalchemy import delete

from src.admin.services.media_buy_readiness_service import MediaBuyReadinessService
from src.core.database.database_session import get_db_session
from src.core.database.models import Creative, CreativeAssignment, MediaBuy, MediaPackage, Principal, Tenant
from tests.factories import stamp_format_identity
from tests.factories.media_buy import bare_package_row, ensure_booked_product
from tests.factories.principal import plaintext_token_for
from tests.utils.database_helpers import bind_factories_to_session, seed_buyer_account, vhost_for

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def test_tenant(integration_db, request):
    """Create a test tenant (requires integration_db fixture)."""
    tenant_id = f"test_readiness_{request.node.name[-20:]}"  # Truncate to avoid long names
    with get_db_session() as session:
        # Required (NOT NULL) and UNIQUE. Nothing routes to this host; it exists to satisfy the column.
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Test Tenant",
            subdomain="test",
            virtual_host=vhost_for(tenant_id),
            is_active=True,
        )
        session.add(tenant)
        session.commit()

    yield tenant_id

    # Cleanup
    with get_db_session() as session:
        session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        session.commit()


@pytest.fixture
def test_principal(integration_db, test_tenant):
    """Create a test principal (requires integration_db and test_tenant fixtures)."""
    principal_id = "test_principal"
    with get_db_session() as session:
        principal = Principal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=test_tenant,
            principal_id=principal_id,
            name="Test Advertiser",
            platform_mappings={"mock": {"advertiser_id": "test_adv_123"}},  # Required field with valid mapping
        )
        session.add(principal)
        session.commit()

    yield principal_id

    # Cleanup - delete in correct order to avoid FK constraint violations
    with get_db_session() as session:
        # Delete creative assignments first (they reference creatives)
        session.execute(delete(CreativeAssignment).where(CreativeAssignment.tenant_id == test_tenant))
        # Delete any remaining creatives that reference this principal
        session.execute(
            delete(Creative).where(Creative.tenant_id == test_tenant, Creative.principal_id == principal_id)
        )
        # Now safe to delete principal
        session.execute(
            delete(Principal).where(Principal.tenant_id == test_tenant, Principal.principal_id == principal_id)
        )
        session.commit()


def _hold_product(session, tenant_id: str, product_id: str = "prod_1") -> None:
    """The tenant holds *product_id*, which a package row books (``fk_media_packages_product``)."""
    with bind_factories_to_session(session):
        ensure_booked_product(session, session.get(Tenant, tenant_id), product_id)


class TestMediaBuyReadinessService:
    """Test readiness state computation."""

    def test_draft_state_no_packages(self, test_tenant, test_principal):
        """Media buy with no packages should be 'draft'."""
        media_buy_id = "mb_draft"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy with no packages
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Draft Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now + timedelta(days=1)).date(),
                end_date=(now + timedelta(days=7)).date(),
                start_time=now + timedelta(days=1),
                end_time=now + timedelta(days=7),
                status="active",
                raw_request={"packages": []},  # No packages
            )
            session.add(media_buy)
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "draft"
        assert not readiness["is_ready_to_activate"]
        assert readiness["packages_total"] == 0

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_needs_creatives_state(self, test_tenant, test_principal):
        """Media buy with packages but no creatives should be 'needs_creatives'."""
        media_buy_id = "mb_needs_creatives"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy with packages but no creative assignments
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Needs Creatives Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now + timedelta(days=1)).date(),
                end_date=(now + timedelta(days=7)).date(),
                start_time=now + timedelta(days=1),
                end_time=now + timedelta(days=7),
                status="active",
                raw_request={"packages": [{"package_id": "pkg_1", "product_id": "prod_1"}]},
            )
            session.add(media_buy)
            # Readiness counts the buy's package rows, which create_media_buy writes beside the request.
            _hold_product(session, test_tenant)
            media_buy.packages.append(bare_package_row(media_buy_id, "pkg_1", "prod_1"))
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "needs_creatives"
        assert not readiness["is_ready_to_activate"]
        assert readiness["packages_total"] == 1
        assert readiness["packages_with_creatives"] == 0
        assert "missing creative assignments" in readiness["blocking_issues"][0]

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id == media_buy_id))
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_needs_approval_state(self, test_tenant, test_principal):
        """Media buy awaiting manual approval should be 'needs_approval'."""
        media_buy_id = "mb_needs_approval"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy with pending_approval status
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Needs Approval Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now + timedelta(days=1)).date(),
                end_date=(now + timedelta(days=7)).date(),
                start_time=now + timedelta(days=1),
                end_time=now + timedelta(days=7),
                status="pending_approval",  # Media buy itself needs approval
                raw_request={"packages": [{"package_id": "pkg_1", "product_id": "prod_1"}]},
            )
            session.add(media_buy)
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "needs_approval"
        assert not readiness["is_ready_to_activate"]

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_scheduled_state(self, test_tenant, test_principal):
        """Media buy ready but before start date should be 'scheduled'."""
        media_buy_id = "mb_scheduled"
        creative_id = "cr_approved"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy starting in future
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Scheduled Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now + timedelta(days=1)).date(),
                end_date=(now + timedelta(days=7)).date(),
                start_time=now + timedelta(days=1),
                end_time=now + timedelta(days=7),
                status="active",
                raw_request={"packages": [{"package_id": "pkg_1", "product_id": "prod_1"}]},
            )
            session.add(media_buy)
            # An assignment's package is a foreign key to the buy's own package rows.
            _hold_product(session, test_tenant)
            media_buy.packages.append(bare_package_row(media_buy_id, "pkg_1", "prod_1"))
            session.flush()  # Ensure media buy exists before creating creative assignment

            # Create approved creative
            creative = Creative(
                creative_id=creative_id,
                tenant_id=test_tenant,
                principal_id=test_principal,
                name="Approved Creative",
                status="approved",
                data={},
            )
            stamp_format_identity(creative, format_id="display_300x250")
            session.add(creative)

            # Create assignment
            assignment = CreativeAssignment(
                assignment_id="assign_1",
                tenant_id=test_tenant,
                principal_id=test_principal,
                creative_id=creative_id,
                media_buy_id=media_buy_id,
                package_id="pkg_1",
            )
            session.add(assignment)
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "scheduled"
        assert readiness["is_ready_to_activate"]
        assert readiness["creatives_approved"] == 1
        assert len(readiness["blocking_issues"]) == 0

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(CreativeAssignment).where(CreativeAssignment.media_buy_id == media_buy_id))
            session.execute(delete(Creative).where(Creative.creative_id == creative_id))
            session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id == media_buy_id))
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_live_state(self, test_tenant, test_principal):
        """Media buy during flight with approved creatives should be 'live'."""
        media_buy_id = "mb_live"
        creative_id = "cr_live"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy currently in flight
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Live Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now - timedelta(days=1)).date(),
                end_date=(now + timedelta(days=6)).date(),
                start_time=now - timedelta(days=1),
                end_time=now + timedelta(days=6),
                status="active",
                raw_request={"packages": [{"package_id": "pkg_1", "product_id": "prod_1"}]},
            )
            session.add(media_buy)
            # An assignment's package is a foreign key to the buy's own package rows.
            _hold_product(session, test_tenant)
            media_buy.packages.append(bare_package_row(media_buy_id, "pkg_1", "prod_1"))
            session.flush()  # Ensure media buy exists before creating creative assignment

            # Create approved creative
            creative = Creative(
                creative_id=creative_id,
                tenant_id=test_tenant,
                principal_id=test_principal,
                name="Live Creative",
                status="approved",
                data={},
            )
            stamp_format_identity(creative, format_id="display_300x250")
            session.add(creative)

            # Create assignment
            assignment = CreativeAssignment(
                assignment_id="assign_1",
                tenant_id=test_tenant,
                principal_id=test_principal,
                creative_id=creative_id,
                media_buy_id=media_buy_id,
                package_id="pkg_1",
            )
            session.add(assignment)
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "live"
        assert readiness["is_ready_to_activate"]

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(CreativeAssignment).where(CreativeAssignment.media_buy_id == media_buy_id))
            session.execute(delete(Creative).where(Creative.creative_id == creative_id))
            session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id == media_buy_id))
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_completed_state(self, test_tenant, test_principal):
        """Media buy past end date should be 'completed'."""
        media_buy_id = "mb_completed"
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create media buy that ended yesterday
            media_buy = MediaBuy(
                media_buy_id=media_buy_id,
                tenant_id=test_tenant,
                account_id=seed_buyer_account(session, test_tenant),
                principal_id=test_principal,
                order_name="Completed Order",
                advertiser_name="Test Advertiser",
                budget=1000.0,
                start_date=(now - timedelta(days=7)).date(),
                end_date=(now - timedelta(days=1)).date(),
                start_time=now - timedelta(days=7),
                end_time=now - timedelta(days=1),
                status="completed",
                raw_request={"packages": []},
            )
            session.add(media_buy)
            session.commit()

        # Check readiness
        readiness = MediaBuyReadinessService.get_readiness_state(media_buy_id, test_tenant)
        assert readiness["state"] == "completed"

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id))
            session.commit()

    def test_tenant_readiness_summary(self, test_tenant, test_principal):
        """Test tenant-wide readiness summary."""
        now = datetime.now(UTC)

        with get_db_session() as session:
            # Create multiple media buys in different states
            media_buys = [
                MediaBuy(
                    media_buy_id="mb_live_1",
                    tenant_id=test_tenant,
                    account_id=seed_buyer_account(session, test_tenant),
                    principal_id=test_principal,
                    order_name="Live 1",
                    advertiser_name="Test",
                    budget=1000.0,
                    start_date=(now - timedelta(days=1)).date(),
                    end_date=(now + timedelta(days=6)).date(),
                    start_time=now - timedelta(days=1),
                    end_time=now + timedelta(days=6),
                    status="active",
                    raw_request={"packages": []},
                ),
                MediaBuy(
                    media_buy_id="mb_completed_1",
                    tenant_id=test_tenant,
                    account_id=seed_buyer_account(session, test_tenant),
                    principal_id=test_principal,
                    order_name="Completed 1",
                    advertiser_name="Test",
                    budget=1000.0,
                    start_date=(now - timedelta(days=7)).date(),
                    end_date=(now - timedelta(days=1)).date(),
                    start_time=now - timedelta(days=7),
                    end_time=now - timedelta(days=1),
                    status="completed",
                    raw_request={"packages": []},
                ),
            ]
            for mb in media_buys:
                session.add(mb)
            session.commit()

        # Get summary
        summary = MediaBuyReadinessService.get_tenant_readiness_summary(test_tenant)
        assert summary["completed"] >= 1
        # Note: exact counts depend on how empty buys are classified

        # Cleanup
        with get_db_session() as session:
            session.execute(delete(MediaBuy).where(MediaBuy.tenant_id == test_tenant))
            session.commit()
