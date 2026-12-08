"""The real create/approval controllers own GAM's seller bookkeeping.

A flush failure cannot be placed inside a transaction by a wire scenario.
These PostgreSQL contracts dispatch the real REST create and approval service,
replace only external vendor boundaries, and observe actual wire errors.
"""

from contextlib import contextmanager

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from src.core.database.models import AdapterConfig, MediaBuy, MediaPackage, SyncJob, WorkflowStep
from src.core.database.repositories.uow import MediaBuyUoW, WorkflowUoW
from src.core.tools.media_buy_create import ApprovalOutcome
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.transport import Transport
from tests.helpers.media_buy_approval import finish_order_approval_workers
from tests.helpers.tls_material import start_tls_origin

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _workflow_notices(receiver):
    """Legacy workflow attachments identify the action by its real step ID.

    Generic create/review/failure notices use Block Kit and are independent
    audit events on the same operator receiver.
    """
    notices = []
    for request in receiver.requests:
        for attachment in request.json().get("attachments", []):
            fields = {field["title"]: field["value"] for field in attachment.get("fields", [])}
            if "Step ID" in fields:
                notices.append(fields)
    return notices


@contextmanager
def _controller_env(*, auto_create):
    with MediaBuyTransactionEnv(auto_create_media_buys=auto_create) as env:
        tenant, _principal = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        product, pricing = env.setup_product_chain(tenant, delivery_type="guaranteed")
        env.sell_through_gam(advertiser_id="123", products=[product])
        # GAM onboarding replaces the original Mock adapter configuration.
        # State the approval policy on the actual adapter the controller builds.
        env.get_one(AdapterConfig, tenant_id=tenant.tenant_id).gam_manual_approval_required = not auto_create
        env._configure_gam_client(order_approval_faults=["ForecastingError.NO_FORECAST_YET"])
        receiver = start_tls_origin(env._guard, "bookkeeping controller Slack receiver")
        tenant.slack_webhook_url = receiver.base_url
        env.get_session().commit()
        tenant_id = tenant.tenant_id
        env._guard("controller approval workers", lambda: finish_order_approval_workers(env, tenant_id, cancel=True))
        payload = CreateMediaBuyRequestFactory.payload(
            account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            packages=[
                PackageRequestFactory.payload(
                    product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                )
            ],
        )
        yield env, tenant_id, receiver, payload


def test_required_bookkeeping_write_failure_is_a_wire_error_and_rolls_back_seller(integration_db):
    with _controller_env(auto_create=True) as (env, tenant_id, receiver, payload):
        reached = []

        def fail_required_write(session, flush_context):
            pending = [row for row in session.new if isinstance(row, SyncJob) and row.sync_type == "order_approval"]
            if not pending:
                return
            [job] = pending
            # SQL has executed, while after_flush still exposes the flushed new
            # rows. Failure here must roll back both required seller records.
            assert any(isinstance(row, WorkflowStep) and row.tool_name == "activate_gam_order" for row in session.new)
            reached.append(job.sync_id)
            raise RuntimeError("controlled required bookkeeping failure")

        event.listen(Session, "after_flush", fail_required_write)
        try:
            result = env.call_via(Transport.REST, **payload)
        finally:
            event.remove(Session, "after_flush", fail_required_write)

        result.assert_wire_error("SERVICE_UNAVAILABLE", recovery="transient")
        error = result.wire_error_object()
        assert "controlled required bookkeeping failure" not in error["message"]
        assert error.get("details") is None
        assert "internal_detail" not in error
        assert len(reached) == 1, "the real controller never attempted the required job write"
        env.get_session().expire_all()
        assert env.query(MediaBuy, tenant_id=tenant_id) == []
        assert env.query(MediaPackage) == []
        assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
        assert env.query(SyncJob, tenant_id=tenant_id) == []
        assert _workflow_notices(receiver) == []
        assert len(env.gam_objects_created("OrderService", "createOrders")) == 1
        [attempt] = env.query(WorkflowStep, tool_name="create_media_buy")
        assert attempt.status == "failed"


def test_approval_retry_success_clears_initial_polling_requirement(integration_db):
    with _controller_env(auto_create=False) as (env, tenant_id, receiver, payload):
        initial = env.call_via(Transport.REST, **payload)
        assert not initial.is_error, initial.wire_error_envelope
        assert initial.require_wire()["status"] == "submitted"
        [pending] = env.media_buys_awaiting_approval()
        media_buy_id = pending.media_buy_id
        observed = []
        assert _workflow_notices(receiver) == []

        def observe_committed_notice():
            # This runs on the actual receiver's thread and owns an independent
            # connection, rather than sharing the test's SQLAlchemy session.
            with MediaBuyUoW(tenant_id) as reader:
                assert reader.media_buys is not None
                workflows = reader.join(WorkflowUoW).workflows
                assert workflows is not None
                [step] = [step for step in workflows.get_all_steps() if step.tool_name == "activate_gam_order"]
                buy = reader.media_buys.get_by_id(media_buy_id)
                assert buy is not None
                observed.append((step.step_id, buy.status))

        receiver.on_request = observe_committed_notice
        approved = env.approve_pending_media_buy()
        assert approved.outcome is ApprovalOutcome.EXECUTED
        env.get_session().expire_all()
        [step] = env.query(WorkflowStep, tool_name="activate_gam_order")
        [order] = env.gam_objects_created("OrderService", "createOrders")
        assert step.request_data["order_id"] == str(order["id"])
        assert _workflow_notices(receiver) == [
            {
                "Step ID": step.step_id,
                "Platform": "Google Ad Manager",
                "Automation Mode": "Confirmation Required",
                "Action Required": f"Review GAM Order {order['id']} in your GAM account",
            }
        ]
        assert observed == [(step.step_id, approved.status)]
        assert env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval") == []
        assert env.get_one(MediaBuy, media_buy_id=media_buy_id).status == approved.status
