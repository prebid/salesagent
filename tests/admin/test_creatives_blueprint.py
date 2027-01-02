"""Integration tests for the creatives admin blueprint.

Tests creative review, approval, and rejection via Flask test client.
Requires PostgreSQL (integration_db fixture).
"""

import uuid
from datetime import UTC, datetime
from typing import NamedTuple
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select

from src.admin.app import create_app
from src.core.database.database_session import get_db_session
from src.core.database.models import Creative, Principal, Tenant
from src.core.tools.media_buy_create import CreativePushFailure
from tests.factories import stamp_format_identity
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.principal import plaintext_token_for
from tests.helpers.admin_session import admin_auth_session
from tests.helpers.media_buy_approval import (
    ADAPTER_BOUNDARY,
    adapter_success,
    seed_pending_buy,
    uploadable_creative,
)
from tests.helpers.media_buy_write_seam import MediaBuyState, assert_status_move_carried_bookkeeping
from tests.utils.database_helpers import create_tenant_with_timestamps, seed_buyer_account

app = create_app()

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

_TENANT_ID = "creative_test_tenant"
_PRINCIPAL_ID = "creative_test_principal"

# Patch target: post-commit side effects (webhooks, Slack) — prevent network calls
_SIDE_EFFECTS_PATCH = "src.admin.blueprints.creatives._send_post_commit_side_effects"


@pytest.fixture
def client():
    """Flask test client with test configuration."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SESSION_COOKIE_PATH"] = "/"
    with app.test_client() as client:
        yield client


@pytest.fixture
def test_tenant(integration_db):
    """Create a test tenant and principal for creative tests."""
    with get_db_session() as session:
        try:
            session.execute(delete(Creative).where(Creative.tenant_id == _TENANT_ID))
            session.execute(delete(Principal).where(Principal.tenant_id == _TENANT_ID))
            session.execute(delete(Tenant).where(Tenant.tenant_id == _TENANT_ID))
            session.commit()
        except Exception:
            session.rollback()

        tenant = create_tenant_with_timestamps(
            tenant_id=_TENANT_ID,
            name="Creative Test Tenant",
            subdomain="creative-test",
            is_active=True,
        )
        session.add(tenant)

        principal = Principal.with_token(
            plaintext_token_for(_PRINCIPAL_ID),
            tenant_id=_TENANT_ID,
            principal_id=_PRINCIPAL_ID,
            name="Creative Test Principal",
            platform_mappings={"mock": {"advertiser_id": "test_advertiser"}},
        )
        session.add(principal)
        session.commit()

    return _TENANT_ID


def _review_url(
    tenant_id: str,
    creative_id: str,
    action: str,
    *,
    principal_id: str = _PRINCIPAL_ID,
    account_id: str = DEFAULT_TEST_ACCOUNT_ID,
) -> str:
    """The operator route *action* of a creative, named by its whole key: principal, account, id."""
    return f"/tenant/{tenant_id}/creatives/review/{principal_id}/{account_id}/{creative_id}/{action}"


def _create_creative(tenant_id: str, status: str = "pending") -> str:
    """Create a test creative in the database. Returns creative_id.

    The format identity is stamped by ``stamp_format_identity`` rather than spelled as
    columns: the creative-identity collapse dropped ``agent_url`` and ``format`` from the
    table in favour of the four columns ``_identity_columns`` derives, and the shared helper
    derives them through the same mapping ``CreativeRepository.create`` uses. Its default
    reference is a format the reference agent serves; a legacy id stamped at any other
    agent has no canonical projection and production refuses it.
    """
    creative_id = f"cre_{uuid.uuid4().hex[:12]}"
    now = datetime.now(UTC)
    creative = Creative(
        creative_id=creative_id,
        tenant_id=tenant_id,
        principal_id=_PRINCIPAL_ID,
        name="Test Creative",
        status=status,
        data={},
        created_at=now,
        updated_at=now,
    )
    stamp_format_identity(creative)
    with get_db_session() as session:
        creative.account_id = seed_buyer_account(session, tenant_id)
        session.add(creative)
        session.commit()
    return creative_id


class TestCreativesReviewPage:
    """Test the unified creative review page."""

    def test_review_page_returns_200(self, client, test_tenant):
        """GET /tenant/<tid>/creatives/review returns 200."""
        admin_auth_session(client, test_tenant)
        response = client.get(f"/tenant/{test_tenant}/creatives/review")
        assert response.status_code == 200

    def test_review_page_shows_pending_creatives(self, client, test_tenant):
        """Review page includes names of pending creatives."""
        admin_auth_session(client, test_tenant)
        _create_creative(test_tenant, status="pending")

        response = client.get(f"/tenant/{test_tenant}/creatives/review")
        html = response.data.decode()
        assert "Test Creative" in html


class TestCreativeApproval:
    """Test creative approval endpoint."""

    def test_approve_creative_sets_status_approved(self, client, test_tenant):
        """POST approve sets the creative status to 'approved'."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative(test_tenant, status="pending")

        with patch(_SIDE_EFFECTS_PATCH):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={"approved_by": "test@example.com"},
            )

        assert response.status_code == 200
        data = response.get_json()
        assert "error" not in data

        with get_db_session() as session:
            creative = session.scalars(
                select(Creative).where(
                    Creative.creative_id == creative_id,
                    Creative.tenant_id == test_tenant,
                )
            ).first()
        assert creative is not None
        assert creative.status == "approved"
        assert creative.approved_by == "test@example.com"

    def test_approve_creates_review_record(self, client, test_tenant):
        """POST approve creates a CreativeReview record."""
        from src.core.database.models import CreativeReview

        admin_auth_session(client, test_tenant)
        creative_id = _create_creative(test_tenant, status="pending")

        with patch(_SIDE_EFFECTS_PATCH):
            client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        with get_db_session() as session:
            review = session.scalars(
                select(CreativeReview).where(
                    CreativeReview.creative_id == creative_id,
                    CreativeReview.tenant_id == test_tenant,
                )
            ).first()
        assert review is not None
        assert review.final_decision == "approved"
        assert review.review_type == "human"

    def test_approve_nonexistent_creative_returns_404(self, client, test_tenant):
        """POST approve for a nonexistent creative returns 404."""
        admin_auth_session(client, test_tenant)
        with patch(_SIDE_EFFECTS_PATCH):
            response = client.post(
                _review_url(test_tenant, "nonexistent_cre_id", "approve"),
                content_type="application/json",
                json={},
            )
        assert response.status_code == 404


def _lookup_tenant_principal(session, tenant_id: str):
    """Load tenant + principal created by the test_tenant fixture."""
    from sqlalchemy import select as sa_select

    from src.core.database.models import Principal as PrincipalModel
    from src.core.database.models import Tenant as TenantModel

    tenant = session.scalars(sa_select(TenantModel).filter_by(tenant_id=tenant_id)).first()
    principal = session.scalars(
        sa_select(PrincipalModel).filter_by(tenant_id=tenant_id, principal_id=_PRINCIPAL_ID)
    ).first()
    return tenant, principal


def _create_creative_for_retro_push(session, tenant_id: str, status: str = "pending_review") -> str:
    """Create a creative via factories (requires factory_session fixture)."""
    from tests.factories import CreativeFactory

    tenant, principal = _lookup_tenant_principal(session, tenant_id)
    creative = CreativeFactory(
        tenant=tenant,
        principal=principal,
        status=status,
        creative_id=f"cre_{uuid.uuid4().hex[:12]}",
        name="Test Creative",
    )
    return creative.creative_id


def _create_active_media_buy(session, tenant_id: str, status: str = "active", **columns) -> tuple[str, str]:
    """Create a media buy + package with a platform_order_id (requires factory_session).

    ``**columns`` forwards persisted column values (e.g. the flight window) to the
    factory, so a test that needs the buy placed relative to "now" says so instead of
    reaching past the factory.
    """
    from tests.factories import MediaBuyFactory, MediaPackageFactory

    tenant, principal = _lookup_tenant_principal(session, tenant_id)
    mb = MediaBuyFactory(tenant=tenant, principal=principal, status=status, **columns)
    pkg = MediaPackageFactory(
        media_buy=mb,
        package_config={"platform_order_id": "gam_order_test", "platform_line_item_id": "gam_li_test"},
    )
    return mb.media_buy_id, pkg.package_id


def _create_assignment(session, tenant_id: str, creative_id: str, media_buy_id: str, package_id: str) -> str:
    """Create a CreativeAssignment linking creative to media buy (requires factory_session)."""
    from sqlalchemy import select as sa_select

    from src.core.database.models import Creative as CreativeModel
    from src.core.database.models import MediaBuy as MediaBuyModel
    from tests.factories import CreativeAssignmentFactory

    creative = session.scalars(sa_select(CreativeModel).filter_by(tenant_id=tenant_id, creative_id=creative_id)).first()
    media_buy = session.scalars(
        sa_select(MediaBuyModel).filter_by(tenant_id=tenant_id, media_buy_id=media_buy_id)
    ).first()
    asgn = CreativeAssignmentFactory(creative=creative, media_buy=media_buy, package_id=package_id)
    return asgn.assignment_id


# Patch at the use site: creatives.py binds this name via `from ... import`, so the
# definition module (src.core.tools.media_buy_create) is not where the call resolves.
_PUSH_PATCH = "src.admin.blueprints.creatives.push_creative_to_existing_buy"


class _HeldBuy(NamedTuple):
    """A buy waiting on exactly one creative, and that creative."""

    buy: object
    creative: object

    @property
    def tenant_id(self) -> str:
        return self.buy.tenant_id

    @property
    def media_buy_id(self) -> str:
        return self.buy.media_buy_id


def _seed_buy_held_on_one_creative(*, starts_in_days: int) -> _HeldBuy:
    """A ``pending_creatives`` buy whose only creative is still awaiting review.

    Approving that creative is what unblocks the buy, and the unblocking runs the REAL
    ``execute_approved_media_buy`` — so the buy needs everything that callee
    reconstructs from (see ``seed_pending_buy``) and the creative needs assets the
    pre-upload asset gate can read (see ``uploadable_creative``). The creative is assigned to
    the buy's own package, as every production writer assigns one: the approval reads each
    assigned creative for the package it is assigned to.
    """
    from tests.factories import CreativeAssignmentFactory, CreativeFactory

    buy = seed_pending_buy(starts_in_days=starts_in_days, status="pending_creatives")
    creative = uploadable_creative(
        CreativeFactory,
        tenant=buy.tenant,
        principal=buy.principal,
        status="pending_review",
    )
    (package,) = buy.media_buy.packages
    CreativeAssignmentFactory(creative=creative, media_buy=buy.media_buy, package_id=package.package_id)
    return _HeldBuy(buy, creative)


class TestCreativeApprovalRetroactivePush:
    """approve_creative triggers retroactive push for already-active media buys (#1038)."""

    def test_active_buy_triggers_retroactive_push(self, client, test_tenant, factory_session):
        """Approving a creative assigned to an active buy calls push_creative_to_existing_buy."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="active")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={"approved_by": "test@example.com"},
            )

        assert response.status_code == 200
        mock_push.assert_called_once_with(
            identity=None,  # the seller's approval: the push resolves the buy's owner
            creative_id=creative_id,
            media_buy_id=media_buy_id,
            tenant_id=test_tenant,
        )

    def test_pending_creatives_buy_not_retroactively_pushed(self, client, test_tenant, factory_session):
        """Buys in pending_creatives status are handled by the existing loop, not the retroactive one."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="pending_creatives")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        mock_push.assert_not_called()

    def test_push_failure_returns_200_with_warnings(self, client, test_tenant, factory_session):
        """Push failure is non-fatal: response is 200 with a warnings field."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="active")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=CreativePushFailure("GAM rejected the creative")),
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        data = response.get_json()
        assert data["success"] is True
        assert any("see server logs" in w for w in data.get("warnings", []))
        assert not any("GAM rejected" in w for w in data.get("warnings", []))

    def test_no_active_buy_no_push_called(self, client, test_tenant, factory_session):
        """Approving a creative with no buy assignments does not call push."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        mock_push.assert_not_called()

    def test_scheduled_buy_triggers_retroactive_push(self, client, test_tenant, factory_session):
        """Buys in 'scheduled' status (approved, not yet started) also get the push."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="scheduled")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        mock_push.assert_called_once_with(
            identity=None,  # the seller's approval: the push resolves the buy's owner
            creative_id=creative_id,
            media_buy_id=media_buy_id,
            tenant_id=test_tenant,
        )

    def test_paused_buy_triggers_retroactive_push(self, client, test_tenant, factory_session):
        """Buys in 'paused' status are live in the ad server and also get the push."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="paused")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        mock_push.assert_called_once_with(
            identity=None,  # the seller's approval: the push resolves the buy's owner
            creative_id=creative_id,
            media_buy_id=media_buy_id,
            tenant_id=test_tenant,
        )

    def test_pending_approval_buy_not_pushed(self, client, test_tenant, factory_session):
        """Buys in pending_approval (not yet sent to GAM) must not trigger push."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative_for_retro_push(factory_session, test_tenant, status="pending_review")
        media_buy_id, package_id = _create_active_media_buy(factory_session, test_tenant, status="pending_approval")
        _create_assignment(factory_session, test_tenant, creative_id, media_buy_id, package_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(_PUSH_PATCH, return_value=None) as mock_push,
        ):
            response = client.post(
                _review_url(test_tenant, creative_id, "approve"),
                content_type="application/json",
                json={},
            )

        assert response.status_code == 200
        mock_push.assert_not_called()


class TestCreativeApprovalUnblocksMediaBuy:
    """The last creative approval unblocks the buy — and that is a mutation of the buy.

    approve_creative reloads the buy through the repository and then writes status /
    approved_at / approved_by onto the returned object, so the buy changes state without
    ``revision`` (the buyer's optimistic-concurrency token) moving and without
    ``confirmed_at`` (the instant the seller committed) being stamped. Routing the write
    through MediaBuyRepository.update_status is what carries both.
    """

    def test_unblocked_buy_bumps_revision_and_preserves_confirmation(self, client, factory_session):
        """Approving the last pending creative moves a pending_creatives buy to active."""
        from src.core.database.repositories import MediaBuyRepository

        seeded = _seed_buy_held_on_one_creative(starts_in_days=-1)
        media_buy_id = seeded.media_buy_id
        creative_id = seeded.creative.creative_id
        admin_auth_session(client, seeded.tenant_id)

        repo = MediaBuyRepository(factory_session, seeded.tenant_id)
        before = repo.get_by_id(media_buy_id)
        before_revision = before.revision
        # The buy starts UNSTAMPED, and that is the point. "pending_creatives" is a HOLD:
        # the ad server has not been contacted, so there is no seller commitment to
        # record. It used to be in models._SELLER_COMMITTED_STATUSES, which stamped a
        # write-once buyer-visible instant at the moment of the hold — a defect reproduced
        # on a real database, and one a buy that later FAILED carried to
        # its grave. Removing that membership is what this fixture now starts from.
        #
        # So this move is the FIRST commitment, not a preservation: approving the last
        # creative drives the buy to "active", the ad server is contacted, and the stamp
        # lands there. This site therefore grades the first stamp at the point commitment
        # actually happens, which is strictly more than the write-once check it replaced.
        before_confirmed_at = before.confirmed_at
        assert before_confirmed_at is None, (
            "fixture must start from a HELD, uncommitted status carrying no commitment instant"
        )

        # execute_approved_media_buy is the SOLE writer of the status below, so mocking
        # it would remove the only writer and leave nothing for these assertions to
        # grade. The ad-server boundary is the one seam stubbed.
        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(ADAPTER_BOUNDARY, side_effect=adapter_success),
        ):
            response = client.post(
                _review_url(seeded.tenant_id, creative_id, "approve", principal_id=seeded.creative.principal_id),
                content_type="application/json",
                json={"approved_by": "test@example.com"},
            )

        assert response.status_code == 200, response.data

        factory_session.expire_all()
        after = MediaBuyState.of(repo.get_by_id(media_buy_id))
        assert after.approved_by == "system"
        # The seeded flight window opened yesterday, so the shared rule picks "active".
        # confirms=True: this move crosses INTO commitment, so it must mint the stamp.
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_creatives", revision=before_revision, confirmed_at=before_confirmed_at),
            after,
            expected_status="active",
            confirms=True,
            subject="approving the last pending creative",
        )

    def test_approval_after_the_flight_end_completes_the_buy(self, client, factory_session):
        """A buy whose creatives are approved AFTER its flight window closed is completed.

        This is the case the route-local copy got wrong. It asked only "is now inside
        the window", and answered ``scheduled`` when it was not — so a campaign that had
        already finished was stamped as one that has not started yet, in the column the
        wire projection reads. A buyer polling get_media_buys would be told their
        finished campaign was waiting to start.

        The shared rule checks the END of the window first, because a buy past its end
        is completed whatever else is true of it. Driven through the real approval route
        rather than by calling the rule, so it grades the route's adoption of it.
        """
        from src.core.database.repositories import MediaBuyRepository

        # A window that opened 60 days ago and closed 30 days ago.
        seeded = _seed_buy_held_on_one_creative(starts_in_days=-60)
        admin_auth_session(client, seeded.tenant_id)

        with (
            patch(_SIDE_EFFECTS_PATCH),
            patch(ADAPTER_BOUNDARY, side_effect=adapter_success),
        ):
            response = client.post(
                _review_url(
                    seeded.tenant_id, seeded.creative.creative_id, "approve", principal_id=seeded.creative.principal_id
                ),
                content_type="application/json",
                json={"approved_by": "test@example.com"},
            )

        assert response.status_code == 200, response.data
        factory_session.expire_all()
        after = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert after.status == "completed", (
            f"a buy approved after its flight window closed must be 'completed', got {after.status!r} "
            f"— 'scheduled' here would report a finished campaign as one that has not started"
        )


class TestCreativeRejection:
    """Test creative rejection endpoint."""

    def test_reject_creative_sets_status_rejected(self, client, test_tenant):
        """POST reject with a reason sets the creative status to 'rejected'."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative(test_tenant, status="pending")

        with patch(_SIDE_EFFECTS_PATCH):
            response = client.post(
                _review_url(test_tenant, creative_id, "reject"),
                content_type="application/json",
                json={"rejection_reason": "Does not comply with brand guidelines"},
            )

        assert response.status_code == 200
        data = response.get_json()
        assert data.get("success") is True

        with get_db_session() as session:
            creative = session.scalars(
                select(Creative).where(
                    Creative.creative_id == creative_id,
                    Creative.tenant_id == test_tenant,
                )
            ).first()
        assert creative is not None
        assert creative.status == "rejected"

    def test_reject_without_reason_returns_400(self, client, test_tenant):
        """POST reject without a rejection_reason returns 400."""
        admin_auth_session(client, test_tenant)
        creative_id = _create_creative(test_tenant, status="pending")

        with patch(_SIDE_EFFECTS_PATCH):
            response = client.post(
                _review_url(test_tenant, creative_id, "reject"),
                content_type="application/json",
                json={},
            )
        assert response.status_code == 400
        data = response.get_json()
        assert "rejection_reason" in data.get("error", "").lower() or "required" in data.get("error", "").lower()
