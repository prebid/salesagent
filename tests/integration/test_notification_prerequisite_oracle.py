"""Grade the prerequisite Then on a real declined workflow, without claiming delivery.

The URL registration is seeded after the real admin rejection: no notification
is sent. This checks persisted prerequisites only; #2132 still owns delivery.
"""

import pytest

from src.core.database.models import WorkflowStep
from tests.bdd.steps.domain.uc002_create_media_buy import then_webhook_notification
from tests.factories import PushNotificationConfigFactory
from tests.harness._base import BareIntegrationEnv
from tests.harness.admin_client import guarded_admin_client
from tests.helpers.media_buy_approval import seed_pending_buy

_REASON = "Budget too low for Q1 campaign"
_URL = "https://buyer.example.com/notification"


@pytest.fixture
def declined_notification_ctx(integration_db, request):
    with BareIntegrationEnv() as env:
        seeded = seed_pending_buy(starts_in_days=1)
        client = guarded_admin_client(env._guard, None, seeded.tenant_id)
        response = client.request(
            "post",
            f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}/approve",
            data={"action": "reject", "reason": _REASON},
        )
        assert response.status_code == 302, response.data
        env.get_session().expire_all()
        step = env.get_one(WorkflowStep, step_id=seeded.step_id)
        assert step is not None and step.status == "rejected"
        assert step.error_message == _REASON
        if request.param == "missing":
            step.error_message = None
        step.request_data = {"push_notification_config": {"url": _URL}}
        PushNotificationConfigFactory(tenant=seeded.tenant, principal=seeded.principal, url=_URL)
        env._commit_factory_data()
        yield {
            "env": env,
            "tenant": seeded.tenant,
            "existing_media_buy": seeded.media_buy,
            "push_notification_config": {"url": _URL},
            "rejection_reason": "Different seller reason" if request.param == "wrong" else _REASON,
        }


@pytest.mark.parametrize("declined_notification_ctx", ["real"], indirect=True)
def test_notification_prerequisite_reads_the_real_workflow_reason(declined_notification_ctx):
    then_webhook_notification(declined_notification_ctx)


@pytest.mark.parametrize("declined_notification_ctx", ["missing", "wrong"], indirect=True)
def test_notification_prerequisite_refuses_absent_or_wrong_workflow_reason(declined_notification_ctx):
    with pytest.raises(AssertionError, match="workflow.*reason"):
        then_webhook_notification(declined_notification_ctx)
