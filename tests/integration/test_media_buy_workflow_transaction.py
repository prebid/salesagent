"""Workflow results are part of the controller's business transaction.

A wire scenario cannot stop a request immediately before its database commit or
inject a failure at that instant. These PostgreSQL tests drive the real REST
controller and observe it through an independent connection at SQLAlchemy's
before_commit event. Vendor boundaries alone are replaced by the harness.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.core.database.models import AdapterConfig, MediaBuy, MediaPackage, WorkflowStep
from src.core.database.repositories.media_buy import MediaBuyRepository
from src.core.database.repositories.uow import MediaBuyUoW, WorkflowUoW
from src.core.exceptions import AdCPAdapterError
from src.core.schemas import UpdateMediaBuyRequest, UpdateMediaBuySubmitted
from tests.factories import MediaBuyFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.media_buy import FIXTURE_PRODUCT_ID
from tests.factories.request import UpdateMediaBuyRequestFactory
from tests.factories.webhook import PushNotificationConfigRequestFactory
from tests.factories.workflow import WorkflowStepFactory
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.transport import Transport
from tests.helpers.placement_reporting import seed_reporting_placement
from tests.helpers.tls_material import start_tls_origin

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def update_env(integration_db):
    with MediaBuyTransactionEnv() as env:
        tenant, principal = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        env.setup_product_chain(tenant, product_id=FIXTURE_PRODUCT_ID)
        buy = MediaBuyFactory(tenant=tenant, principal=principal, status="active", revision=7)
        seed_reporting_placement(env.get_session(), buy)
        env._commit_factory_data()  # noqa: SLF001 — publish factory setup to controller connections
        package = env.query(MediaPackage, media_buy_id=buy.media_buy_id)[0]
        env.webhook_receiver = start_tls_origin(env._guard, "workflow result webhook receiver")
        yield env, buy.media_buy_id, package.package_id, principal


@contextmanager
def _before_business_commit(env, media_buy_id, observe):
    observer = env.get_session()
    reached = []

    def before_commit(session):
        if session is observer or not any(
            isinstance(row, MediaBuy) and row.media_buy_id == media_buy_id for row in session.identity_map.values()
        ):
            return
        observer.expire_all()
        steps = env.get_workflow_steps()
        assert len(steps) == 1, "the real controller did not create its durable attempt"
        step = steps[0]
        reached.append((step.status, step.response_data))
        observe()

    event.listen(Session, "before_commit", before_commit)
    try:
        yield reached
    finally:
        event.remove(Session, "before_commit", before_commit)


def _update_payload(media_buy_id, package_id, *, webhook_url="https://buyer.example/callback"):
    return UpdateMediaBuyRequestFactory.payload(
        media_buy_id=media_buy_id,
        account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
        revision=7,
        paused=True,
        packages=[{"package_id": package_id, "budget": 6000.0}],
        push_notification_config=PushNotificationConfigRequestFactory.payload(url=webhook_url),
    )


def _update(env, media_buy_id, package_id):
    return env.call_via(
        Transport.REST,
        **_update_payload(media_buy_id, package_id, webhook_url=env.webhook_receiver.base_url),
    )


@pytest.mark.parametrize("approval", [False, True], ids=["completed", "requires-approval"])
@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_initial_workflow_result_is_atomic_and_emits_no_inline_webhook(update_env, approval, rollback):
    env, media_buy_id, package_id, _principal = update_env
    env.get_one(AdapterConfig, tenant_id=env.tenant_id).mock_manual_approval_required = approval
    env.get_session().commit()
    original_budget = env.get_one(MediaPackage, media_buy_id=media_buy_id, package_id=package_id).budget

    def before_commit():
        assert env.webhook_receiver.hits == 0
        if rollback:
            raise AdCPAdapterError()

    with _before_business_commit(env, media_buy_id, before_commit) as observed:
        result = _update(env, media_buy_id, package_id)

    if not rollback:
        assert not result.is_error, result.wire_error_envelope
    env.get_session().expire_all()
    steps = env.get_workflow_steps()
    assert len(steps) == 1, result.wire_error_envelope
    step = steps[0]
    buy = env.get_one(MediaBuy, media_buy_id=media_buy_id)
    package = env.get_one(MediaPackage, media_buy_id=media_buy_id, package_id=package_id)
    if rollback:
        result.assert_wire_error("SERVICE_UNAVAILABLE", recovery="transient")
        assert step.status == "failed", "failure audit must outlive the business rollback"
    else:
        assert not result.is_error, result.wire_error_envelope
        assert step.status == ("requires_approval" if approval else "completed")
        assert result.require_wire()["status"] == ("submitted" if approval else "completed")
        if approval:
            assert step.response_data["request_data"]["media_buy_id"] == media_buy_id
            assert step.response_data["request_data"]["paused"] is True
            assert step.response_data["request_data"]["packages"][0]["budget"] == 6000.0
            assert step.comments[-1]["text"] == "Publisher requires manual approval for all media buy updates"
            with WorkflowUoW(env.tenant_id) as owner:
                mappings = owner.workflows.get_mappings_for_step(step.step_id)
                assert [(row.step_id, row.object_type, row.object_id, row.action) for row in mappings] == [
                    (step.step_id, "media_buy", media_buy_id, "update")
                ]
    if rollback or approval:
        assert (buy.status, buy.revision, package.budget) == ("active", 7, original_budget)
    else:
        assert buy.is_paused is True
        assert buy.revision > 7
        assert float(package.budget) == 6000.0
    assert observed == [("in_progress", {})], "an initial result escaped before its business transaction committed"
    assert env.webhook_receiver.hits == 0  # webhooks.mdx: no initial-response webhook, even after commit


def test_required_update_result_flush_failure_rolls_back_without_success_or_mapping(update_env):
    """An unexpected required write failure reaches the real wire and failure fence.

    Preserve the removed unit test's plain Exception fault, not a typed adapter
    refusal. The platform's adcp_error_for/CODE_TABLE maps it to INTERNAL_ERROR
    with transient recovery; that platform-specific choice is upstream-ungraded.
    """
    env, media_buy_id, package_id, _principal = update_env
    env.get_one(AdapterConfig, tenant_id=env.tenant_id).mock_manual_approval_required = True
    env.get_session().commit()

    def seller_state():
        buy = env.get_one(MediaBuy, media_buy_id=media_buy_id)
        package = env.get_one(MediaPackage, media_buy_id=media_buy_id, package_id=package_id)
        return buy.status, buy.is_paused, buy.revision, package.budget

    original = seller_state()
    reached = []

    def fail_required_result(session, _flush_context):
        for row in session.dirty:
            if (
                isinstance(row, WorkflowStep)
                and row.tool_name == "update_media_buy"
                and row.status == "requires_approval"
                and row.context.tenant_id == env.tenant_id
                and row.response_data.get("request_data", {}).get("media_buy_id") == media_buy_id
            ):
                # after_flush has executed the UPDATE; the attempt's earlier
                # durable in_progress INSERT and later failed audit do not match.
                reached.append((row.step_id, row.response_data["status"]))
                raise Exception("Database error: workflow step creation failed")

    event.listen(Session, "after_flush", fail_required_result)
    try:
        result = _update(env, media_buy_id, package_id)
    finally:
        event.remove(Session, "after_flush", fail_required_result)

    result.assert_wire_error("INTERNAL_ERROR", recovery="transient")
    env.get_session().expire_all()
    [step] = env.get_workflow_steps()
    assert reached == [(step.step_id, "submitted")], "the required result never reached its real SQL flush"
    assert step.status == "failed", "failure audit must outlive the required write rollback"
    assert seller_state() == original
    with WorkflowUoW(env.tenant_id) as owner:
        assert owner.workflows.get_mappings_for_step(step.step_id) == []
    assert env.webhook_receiver.hits == 0


def _contending_writer(bind, tenant_id, media_buy_id):
    # This independent writer owns and disposes its failed transaction before
    # the real REST retry. PostgreSQL's lock timeout is the barrier, not a sleep.
    with Session(bind) as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '250ms'"))
        repo = MediaBuyRepository(session, tenant_id)
        repo.lock_revision(media_buy_id)
        repo.update_fields(media_buy_id, name="competing writer")


def test_workflow_result_preserves_revision_lock_until_business_commit(update_env):
    env, media_buy_id, package_id, _principal = update_env

    def prove_lock_is_still_held():
        with ThreadPoolExecutor(max_workers=1) as writers:
            attempt = writers.submit(_contending_writer, env.get_session().bind, env.tenant_id, media_buy_id)
            with pytest.raises(OperationalError) as refused:
                attempt.result(timeout=10)
        assert refused.value.orig.pgcode == "55P03", "the second connection was not refused by the row lock"

    with _before_business_commit(env, media_buy_id, prove_lock_is_still_held) as observed:
        first = _update(env, media_buy_id, package_id)
    assert not first.is_error, first.wire_error_envelope
    assert len(observed) == 1, "the first request never reached its business commit"
    env.get_session().expire_all()
    buy = env.get_one(MediaBuy, media_buy_id=media_buy_id)
    revision = buy.revision
    package = env.get_one(MediaPackage, media_buy_id=media_buy_id, package_id=package_id)
    committed = (buy.is_paused, revision, buy.name, package.budget)
    assert revision > 7
    assert buy.name != "competing writer"

    stale = _update(env, media_buy_id, package_id)
    stale.assert_wire_error("CONFLICT")
    assert stale.wire_error_details("CONFLICT")["current_version"] == str(revision)
    env.get_session().expire_all()
    assert (buy.is_paused, buy.revision, buy.name, package.budget) == committed


def test_joined_initial_result_and_comment_rollback_in_a_preview(update_env):
    env, media_buy_id, package_id, principal = update_env
    step = WorkflowStepFactory(context__principal=principal, status="in_progress", response_data={})
    step_id = step.step_id
    request = UpdateMediaBuyRequest.model_validate(_update_payload(media_buy_id, package_id))
    expected_request = request.model_dump(mode="json")
    with MediaBuyUoW(env.tenant_id, dry_run=True) as preview:
        workflows = preview.join(WorkflowUoW).workflows
        assert workflows is not None
        workflows.record_result(
            step_id,
            UpdateMediaBuySubmitted(task_id=step_id, message="Awaiting review"),
            status="requires_approval",
            request_obj=request,
            add_comment={"user": "system", "comment": "Preview approval"},
        )
        tentative = workflows.get_by_step_id(step_id)
        assert tentative is not None
        assert tentative.status == "requires_approval"
        assert tentative.response_data["status"] == "submitted"
        assert tentative.response_data["request_data"] == expected_request
        assert tentative.comments[-1]["text"] == "Preview approval"
    env.get_session().expire_all()
    stored = env.get_workflow_steps()[0]
    assert stored.step_id == step_id
    assert (stored.status, stored.response_data, stored.comments, stored.completed_at) == ("in_progress", {}, [], None)
