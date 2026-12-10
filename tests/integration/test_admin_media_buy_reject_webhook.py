"""Precise durable revision bookkeeping for trusted Admin approval and rejection.

Buyer-visible task notifications and root context echo are graded by real
four-leg scenarios in local-uc002-task-review-status.feature. The two retained
contracts assert the exact revision/confirmation result of these status writes.
"""

import pytest

from src.core.context_manager import ContextManager
from tests.helpers.media_buy_write_seam import (
    MediaBuyState,
    assert_status_move_carried_bookkeeping,
    read_media_buy_state,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

WEBHOOK_URL = "https://buyer.example.com/adcp-webhook"


@pytest.fixture
def make_pending_media_buy(integration_db):
    """Factory for a pending-approval media buy wired for the admin approve/reject webhook path.

    Builds (via factories + ContextManager production APIs — no session.add in the
    test body) a tenant + principal, a pending_approval media buy, an active
    PushNotificationConfig at WEBHOOK_URL, and a tenant-scoped approval workflow step
    whose ObjectWorkflowMapping ties it to the media buy with action "reject". All rows
    are committed (factories persist on commit; ContextManager commits its own writes)
    so the Flask route's separate get_db_session() sees them.

    ``request_data_context``: optional dict stored as ``request_data["context"]`` on
    the workflow step — drives the approve webhook's context-echo branch.
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.orm import Session as SASession

    from src.core.database.database_session import get_engine
    from tests.factories import (
        ALL_FACTORIES,
        AdapterConfigFactory,
        MediaBuyFactory,
        MediaPackageFactory,
        PricingOptionFactory,
        PrincipalFactory,
        ProductFactory,
        PropertyTagFactory,
        PushNotificationConfigFactory,
        TenantFactory,
    )

    engine = get_engine()
    session = SASession(bind=engine)

    def _make(request_data_context: dict | None = None):
        tenant = TenantFactory(tenant_id="reject_wh_tenant")
        AdapterConfigFactory(tenant=tenant)
        PropertyTagFactory(tenant=tenant, tag_id="all_inventory", name="All Inventory")
        principal = PrincipalFactory(
            tenant=tenant,
            principal_id="reject_wh_principal",
            platform_mappings={"mock": {"id": "reject_wh_advertiser"}},
        )
        # Real product + pricing so the APPROVE path's execute_approved_media_buy
        # can reconstruct and re-execute the stored raw_request (the approve
        # webhook test drives the full adapter-execution branch).
        product = ProductFactory(tenant=tenant, product_id="prod_reject_wh")
        PricingOptionFactory(product=product)
        now = datetime.now(UTC)
        media_buy = MediaBuyFactory(
            tenant=tenant,
            principal=principal,
            media_buy_id="mb_reject_wh",
            status="pending_approval",
            start_time=now + timedelta(days=7),
            end_time=now + timedelta(days=37),
            raw_request={
                "brand": {"domain": "reject-wh.example.com"},
                "po_number": "REJECT-WH-1",
                "start_time": (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": (now + timedelta(days=37)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "packages": [
                    {"product_id": product.product_id, "budget": 5000.0, "pricing_option_id": "cpm_usd_fixed"}
                ],
            },
        )
        # Persisted package row — the approve path's adapter execution reads the
        # buy's MediaPackage records ("No packages found" aborts before the webhook).
        # Its budget and package_config come from the raw_request package, as the
        # pending writer writes them.
        MediaPackageFactory(media_buy=media_buy, package_id="pkg_reject_wh_1")
        PushNotificationConfigFactory(
            tenant=tenant,
            principal=principal,
            url=WEBHOOK_URL,
            is_active=True,
        )

        # Tenant-scoped approval workflow step + object mapping (production API).
        request_data = {
            "push_notification_config": {"url": WEBHOOK_URL},
        }
        if request_data_context is not None:
            request_data["context"] = request_data_context
        cm = ContextManager()
        context = cm.create_context(
            tenant_id=tenant.tenant_id,
            principal_id=principal.principal_id,
        )
        step = cm.create_workflow_step(
            context_id=context.context_id,
            step_type="approval",
            owner="publisher",
            status="requires_approval",
            tool_name="create_media_buy",
            request_data=request_data,
            object_mappings=[
                {
                    "object_type": "media_buy",
                    "object_id": media_buy.media_buy_id,
                    "action": "reject",
                }
            ],
        )

        return {
            "tenant_id": tenant.tenant_id,
            "media_buy_id": media_buy.media_buy_id,
            # The webhook's task_id. Exposed so the expected WebhookTaskContext can
            # NAME it rather than matching it with ANY -- an ANY there would let the
            # route send a webhook keyed on some other step and still pass.
            "step_id": step.step_id,
        }

    try:
        for f in ALL_FACTORIES:
            f._meta.sqlalchemy_session = session
        yield _make
    finally:
        for f in ALL_FACTORIES:
            f._meta.sqlalchemy_session = None
        session.close()


@pytest.fixture
def pending_reject_media_buy(make_pending_media_buy):
    """Pending media buy with NO request_data context (the absent-echo branch)."""
    return make_pending_media_buy()


def _post_approval_action(admin_session, ids: dict, data: dict):
    """Drive the real admin approve/reject route and assert the 302 redirect."""
    resp = admin_session.post(
        f"/tenant/{ids['tenant_id']}/media-buy/{ids['media_buy_id']}/approve",
        data=data,
    )
    assert resp.status_code == 302, f"expected redirect, got {resp.status_code}"


class TestAdminMediaBuyRejectWebhook:
    """Rejecting a pending media buy from the admin UI must fire the buyer webhook."""

    def test_reject_bumps_revision_without_confirming(self, authenticated_admin_session, pending_reject_media_buy):
        """Rejecting the buy is a mutation of the buy: revision moves, confirmation does not.

        approve_media_buy's reject branch assigns media_buy.status = "rejected" directly, so the
        buy changes state while ``revision`` — the buyer's optimistic-concurrency token, which
        must strictly increase on every mutation — stays where it was. Routing the write through
        MediaBuyRepository.update_status is what moves it. "rejected" is NOT in
        models._SELLER_COMMITTED_STATUSES, so this transition must NOT stamp confirmed_at:
        a rejection is the seller declining to commit.
        """
        tenant_id = pending_reject_media_buy["tenant_id"]
        media_buy_id = pending_reject_media_buy["media_buy_id"]

        before = read_media_buy_state(tenant_id, media_buy_id)
        before_revision = before.revision
        assert before.status == "pending_approval"
        assert before.confirmed_at is None, "fixture must start with an unstamped confirmation instant"

        _post_approval_action(
            authenticated_admin_session, pending_reject_media_buy, {"action": "reject", "reason": "test"}
        )

        after = read_media_buy_state(tenant_id, media_buy_id)
        # confirms=False: "rejected" is NOT a committed status, so this move must not
        # mint a commitment instant the seller never made.
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_approval", revision=before_revision, confirmed_at=None),
            after,
            expected_status="rejected",
            confirms=False,
            subject="rejecting the media buy",
        )

    def test_approve_bumps_revision_for_every_status_move(self, authenticated_admin_session, pending_reject_media_buy):
        """An admin approval is ONE status move, so revision must move exactly once.

        THE CONTRACT CHANGED, and this test previously graded the old one: ``bumps=2``
        and ``expected_status="active"``. That was two committed writes for a single
        approval — ``approve_media_buy`` resolved the flight-window status and committed
        it BEFORE calling the adapter, and ``execute_approved_media_buy`` then committed
        an unconditional ``ACTIVE`` over it. Both defects are real and both are named in
        the finding list: the buy was published as ``active`` before its flight window
        opened, and a buyer polling on ``revision`` was handed a token that
        skipped a value for one logical event.

        ``execute_approved_media_buy`` is now the sole post-adapter writer, and the route
        touches nothing after calling it. So the delta is 1, and the status is the
        flight-window rule's answer — ``scheduled`` here, because this fixture's buy is
        approved before its window opens.

        ``bumps`` is an EXACT delta, which is what makes this the grader for the
        single-writer property: if any caller reintroduces a second write, this fails
        rather than looking like a smaller-but-positive increase.
        """
        tenant_id = pending_reject_media_buy["tenant_id"]
        media_buy_id = pending_reject_media_buy["media_buy_id"]

        before = read_media_buy_state(tenant_id, media_buy_id)
        before_revision = before.revision
        assert before.confirmed_at is None, "fixture must start with an unstamped confirmation instant"

        _post_approval_action(authenticated_admin_session, pending_reject_media_buy, {"action": "approve"})

        after = read_media_buy_state(tenant_id, media_buy_id)
        assert after.approved_by == "test@example.com"
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_approval", revision=before_revision, confirmed_at=None),
            after,
            expected_status="scheduled",
            confirms=True,
            subject="admin approval (pending_approval -> scheduled)",
        )
