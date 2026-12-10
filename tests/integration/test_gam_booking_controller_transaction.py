"""The real create/approval controllers own GAM's seller bookkeeping.

A flush failure cannot be placed inside a transaction by a wire scenario.
These PostgreSQL contracts dispatch the real REST create and approval service,
replace only external vendor boundaries, and observe actual wire errors.
"""

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from src.core.database.models import AuditLog, MediaBuy, MediaBuyPlacement, MediaPackage, SyncJob, WorkflowStep
from src.core.tools.media_buy_create import ApprovalOutcome
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.transport import Transport
from tests.helpers.media_buy_approval import booking_controller_env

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


def test_required_bookkeeping_write_failure_is_a_wire_error_and_rolls_back_seller(integration_db):
    with booking_controller_env(auto_create=True) as (env, tenant_id, receiver, payload):
        reached = []

        def fail_required_write(session, flush_context):
            pending = [row for row in session.new if isinstance(row, MediaBuyPlacement)]
            if not pending:
                return
            [placement] = pending
            # The vendor accepted the order and SQL executed on the seller transaction.
            reached.append(placement.order_id)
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
        [receipt] = env.query(AuditLog, tenant_id=tenant_id, operation="adapter.execute")
        assert receipt.success and receipt.details["package_ids"]
        assert len(reached) == 1, "the real controller never attempted the required placement write"
        env.get_session().expire_all()
        assert env.query(MediaBuy, tenant_id=tenant_id) == []
        assert env.query(MediaPackage) == []
        assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
        assert env.query(SyncJob, tenant_id=tenant_id) == []
        assert _workflow_notices(receiver) == []
        [order] = env.gam_objects_created("OrderService", "createOrders")
        assert str(order["id"]) == reached[0]
        assert order["isArchived"] is True
        [attempt] = env.query(WorkflowStep, tool_name="create_media_buy")
        assert attempt.status == "failed"


def test_approval_retry_success_clears_initial_polling_requirement(integration_db):
    with booking_controller_env(auto_create=False) as (env, tenant_id, receiver, payload):
        initial = env.call_via(Transport.REST, **payload)
        assert not initial.is_error, initial.wire_error_envelope
        assert initial.require_wire()["status"] == "submitted"
        [pending] = env.media_buys_awaiting_approval()
        media_buy_id = pending.media_buy_id
        assert env.query(AuditLog, tenant_id=tenant_id, operation="adapter.execute") == []
        assert _workflow_notices(receiver) == []

        approved = env.approve_pending_media_buy()
        assert approved.outcome is ApprovalOutcome.EXECUTED
        env.get_session().expire_all()
        [order] = env.gam_objects_created("OrderService", "createOrders")
        [receipt] = env.query(AuditLog, tenant_id=tenant_id, operation="adapter.execute")
        assert receipt.success and receipt.details["media_buy_id"] == media_buy_id
        assert order["status"] == "APPROVED"
        assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
        assert _workflow_notices(receiver) == []
        assert env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval") == []
        assert env.get_one(MediaBuy, media_buy_id=media_buy_id).status == approved.status


@pytest.mark.parametrize("sandbox", [False, True], ids=["configured", "sandbox"])
def test_seller_review_preserves_requested_campaign_before_execution(integration_db, sandbox):
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.core.database.models import Account, ObjectWorkflowMapping, Tenant, WebhookDeliveryRecord
    from src.services.ai.agents.naming_agent import OrderName

    with booking_controller_env(auto_create=False, forecast_pending=False) as (env, tenant_id, _, payload):
        tenant = env.get_one(Tenant, tenant_id=tenant_id)
        tenant.order_name_template = "{auto_name}"
        connection = tenant.adapter_config
        connection.gam_order_name_template = "{auto_name}"
        connection.gam_network_timezone = "UTC"
        connection.gam_network_currency = "USD"
        connection.gam_trafficker_id = "456"
        tenant.ai_config = {"provider": "anthropic", "model": "claude-x", "api_key": "test-key"}
        env.get_one(Account, tenant_id=tenant_id, account_id=DEFAULT_TEST_ACCOUNT_ID).sandbox = sandbox
        env.get_session().commit()
        payload.update(name="Winter campaign", po_number="PO-51")
        with patch(
            "pydantic_ai.Agent.run", return_value=SimpleNamespace(output=OrderName(name="Generated order"))
        ) as model:
            submitted = env.call_via(Transport.REST, **payload)
            assert not submitted.is_error, submitted.wire_error_envelope
            assert submitted.require_wire()["status"] == "submitted"
            [buy] = env.media_buys_awaiting_approval()
            [step] = env.query(WorkflowStep, tool_name="create_media_buy")
            buy_id, step_id = buy.media_buy_id, step.step_id
            [mapping] = env.query(ObjectWorkflowMapping, object_id=buy_id, object_type="media_buy")
            assert mapping.step_id == step_id
            [notice] = env.query(
                WebhookDeliveryRecord, tenant_id=tenant_id, object_id=buy_id, event_type="slack.media_buy_event"
            )
            assert notice.status == "delivered" and notice.delivered_at is not None
            assert step.status == "requires_approval"
            assert step.request_data["name"] == buy.name == payload["name"]
            assert step.request_data["po_number"] == buy.order_name == payload["po_number"]
            assert env.query(AuditLog, tenant_id=tenant_id, operation="adapter.execute") == []
            assert not env.gam_objects_created("OrderService", "createOrders")
            gam = env.mock["gam_client"].return_value
            gam.GetService("NetworkService").getCurrentNetwork.assert_not_called()
            gam.GetService("UserService").getCurrentUser.assert_not_called()
            model.assert_not_called()

            accepted = env.approve_pending_media_buy()
            assert accepted.outcome is ApprovalOutcome.EXECUTED, accepted.error
        env.get_session().expire_all()
        [completed] = env.query(WorkflowStep, tool_name="create_media_buy")
        assert completed.step_id == step_id and completed.status == "completed"
        [receipt] = env.query(AuditLog, tenant_id=tenant_id, operation="adapter.execute")
        assert receipt.success and receipt.details["media_buy_id"] == buy_id
        assert len(env.gam_objects_created("OrderService", "createOrders")) == (0 if sandbox else 1)


@pytest.mark.parametrize("vendor", ["mock", "gam"])
def test_inline_creative_assignment_on_completed_package(integration_db, vendor):
    from src.core.database.models import CreativeAssignment
    from tests.factories.creative import DEFAULT_CREATIVE_AGENT_URL
    from tests.factories.creative_asset import LIBRARY_IMAGE_FORMAT, library_image_assets

    with MediaBuyTransactionEnv() as env:
        tenant, _principal = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        product, pricing = env.setup_product_chain(tenant)
        if vendor == "gam":
            env.sell_through_gam(advertiser_id="123", products=[product])
        payload = CreateMediaBuyRequestFactory.payload(
            account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            packages=[
                PackageRequestFactory.payload(
                    product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                )
            ],
        )
        payload["packages"][0]["pacing"] = "asap"
        payload["packages"][0]["creatives"] = [
            {
                "creative_id": "inline_1",
                "name": "Banner",
                "format_id": {"agent_url": DEFAULT_CREATIVE_AGENT_URL, "id": LIBRARY_IMAGE_FORMAT},
                "assets": library_image_assets(),
            }
        ]
        result = env.call_via(Transport.REST, **payload)
        assert not result.is_error, result.wire_error_envelope
        wire = result.require_wire()
        assert wire["status"] == "completed"
        [booked] = wire["packages"]
        [stored] = env.query(CreativeAssignment, media_buy_id=wire["media_buy_id"], package_id=booked["package_id"])
        assert (
            [assignment["creative_id"] for assignment in booked["creative_assignments"]]
            == [stored.creative_id]
            == ["inline_1"]
        )


def test_refused_booking_preserves_one_failed_execution_receipt(integration_db):
    from tests.factories.core import set_adapter_test_behavior

    with MediaBuyTransactionEnv() as env:
        tenant, _principal = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        product, pricing = env.setup_product_chain(tenant)
        set_adapter_test_behavior(env, tenant.tenant_id, fail_on_create=True, manual_approval_required=False)
        result = env.call_via(
            Transport.REST,
            **CreateMediaBuyRequestFactory.payload(
                account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
                packages=[
                    PackageRequestFactory.payload(
                        product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                    )
                ],
            ),
        )
        result.assert_wire_error("SERVICE_UNAVAILABLE", recovery="transient")
        [receipt] = env.query(AuditLog, tenant_id=tenant.tenant_id, operation="adapter.execute")
        assert receipt.success is False
        assert receipt.error_message == "SERVICE_UNAVAILABLE"
        assert receipt.adapter_id == tenant.adapter_config.connection_id
        assert env.query(MediaBuyPlacement, media_buy_id=receipt.details["media_buy_id"]) == []


@pytest.mark.parametrize(
    ("mode", "review"), [(None, True), ("manual", True), ("confirmation_required", True), ("automatic", False)]
)
def test_broadstreet_product_decodes_review_policy_when_bound(integration_db, mode, review):
    from src.core.database.repositories.product import ProductRepository
    from tests.factories import AdapterConfigFactory

    with MediaBuyTransactionEnv() as env:
        tenant, _principal = env.setup_default_data(human_review_required=False)
        connection = AdapterConfigFactory(tenant=tenant, adapter_type="broadstreet")
        product, _pricing = env.setup_product_chain(tenant, connection_id=connection.connection_id)
        repo = ProductRepository(env.get_session(), tenant.tenant_id)
        values = {"targeted_zone_ids": ["123"]}
        if mode is not None:
            values["automation_mode"] = mode
        repo.set_connection_config(product, connection.connection_id, values)
        snapshot = repo.connection_inputs([product.product_id])[product.product_id]
        assert (connection.connection_id in snapshot.review_connections) is review


def test_changed_connection_plan_requires_review_before_booking_both_owners(integration_db):
    from src.core.database.repositories.product import ProductRepository
    from tests.factories import AdapterConfigFactory

    with MediaBuyTransactionEnv() as env:
        tenant, _principal = env.setup_default_data(human_review_required=True)
        env.setup_default_account()
        first = tenant.adapter_config
        second = AdapterConfigFactory(tenant=tenant, adapter_type="mock")
        owner_ids = {first.connection_id, second.connection_id}
        products = [
            env.setup_product_chain(tenant, product_id=f"product_{index}", connection_id=owner.connection_id)
            for index, owner in enumerate((first, second))
        ]
        payload = CreateMediaBuyRequestFactory.payload(
            account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            packages=[
                PackageRequestFactory.payload(
                    product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                )
                for product, pricing in products
            ],
        )
        initial = env.call_via(Transport.REST, **payload)
        assert not initial.is_error, initial.wire_error_envelope
        assert initial.require_wire()["status"] == "submitted"
        [pending] = env.media_buys_awaiting_approval()
        buy_id = pending.media_buy_id
        [step] = env.query(WorkflowStep, tool_name="create_media_buy")
        original_step_id = step.step_id
        reviewed_hash = step.transaction_details["booking_plan_hash"]
        assert env.query(MediaBuyPlacement, media_buy_id=buy_id) == []
        product_repository = ProductRepository(env.get_session(), tenant.tenant_id)
        product_repository.set_connection_config(products[0][0], first.connection_id, {"daily_impressions": 1250})
        env.get_session().commit()

        changed = env.approve_pending_media_buy()
        assert changed.outcome is ApprovalOutcome.REVIEW_REQUIRED, changed.error
        env.get_session().expire_all()
        refreshed = env.get_one(WorkflowStep, step_id=original_step_id)
        assert refreshed.status == "requires_approval"
        assert refreshed.transaction_details["booking_plan_hash"] != reviewed_hash
        assert env.query(MediaBuyPlacement, media_buy_id=buy_id) == []

        accepted = env.approve_pending_media_buy()
        assert accepted.outcome is ApprovalOutcome.EXECUTED, accepted.error
        env.get_session().expire_all()
        assert {row.connection_id for row in env.query(MediaBuyPlacement, media_buy_id=buy_id)} == owner_ids
        assert env.get_one(WorkflowStep, step_id=original_step_id).status == "completed"
