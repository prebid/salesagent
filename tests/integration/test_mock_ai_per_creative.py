"""Per-creative review belongs to the seller, independently of native trafficking.

These replace the retired simulator's private review hook. The seller's actual
background reviewer owns its PostgreSQL transaction and commits each verdict.
Only the external model call is replaced; marker interpretation exists in that
model fixture, never in the adapter. There is no public call for this worker's
per-row transaction, so its independent committed records are the oracle.
"""

from types import SimpleNamespace

import pytest

from src.admin.blueprints.creatives import _ai_review_creative, _ai_review_executor
from src.core.database.repositories.uow import AdminCreativeUoW
from src.services.ai.agents.review_agent import CreativeReviewResult
from tests.factories import CreativeFactory, PrincipalFactory, TenantFactory
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class PerCreativeReviewEnv(IntegrationEnv):
    EXTERNAL_PATCHES = {"model_run": "pydantic_ai.Agent.run"}
    ASYNC_PATCHES = {"model_run"}

    def arrange(self):
        tenant = TenantFactory(
            ad_server="mock",
            approval_mode="ai-powered",
            creative_review_criteria="Approve suitable creatives; reject unsuitable content; ask a human when uncertain.",
            ai_config={"provider": "gemini", "api_key": "seller-owned-review-key"},
        )
        self.switch_tenant(tenant.tenant_id)
        self.principal = PrincipalFactory(tenant=tenant)
        self.tenant = tenant

        async def model_reply(prompt, **kwargs):
            if "[REJECT:" in prompt:
                decision, reason = "REJECT", "Missing required creative content"
            elif "[ASK:" in prompt:
                decision, reason = "REQUIRE HUMAN APPROVAL", "A reviewer must supply the missing information"
            else:
                decision, reason = "APPROVE", "Suitable creative content"
            return SimpleNamespace(output=CreativeReviewResult(decision=decision, reason=reason, confidence="high"))

        self.mock["model_run"].side_effect = model_reply

    def review(self, names):
        rows = [CreativeFactory(tenant=self.tenant, principal=self.principal, name=name) for name in names]
        futures = [_ai_review_executor.submit(self._review_one, row.creative_id) for row in rows]
        committed = [future.result(timeout=30) for future in futures]
        assert self.mock["model_run"].await_count == len(rows)
        prompts = [call.args[0] for call in self.mock["model_run"].await_args_list]
        assert all(sum(f"- Name: {name}\n" in prompt for prompt in prompts) == 1 for name in names)
        assert all(error is None for _status, _decision, error in committed)
        assert all(decision == status for status, decision, _error in committed)
        return [status for status, _decision, _error in committed]

    def _review_one(self, creative_id):
        # The real job commits and releases its UoW. This subsequent read is in
        # the worker thread, never the factory session held by the test thread.
        _ai_review_creative(creative_id, self.tenant_id)
        with AdminCreativeUoW(self.tenant_id) as uow:
            row = uow.creatives.admin_get_by_id(creative_id)
            assert row is not None
            return row.status, row.data["ai_review"]["decision"], row.data.get("ai_review_error")


def test_per_creative_ai_orchestration(integration_db):
    with PerCreativeReviewEnv() as env:
        env.arrange()
        assert env.review(
            [
                "Banner Ad [APPROVE]",
                "Banner Ad [REJECT:missing click URL]",
                "Banner Ad [ASK:brand logo]",
            ]
        ) == ["approved", "rejected", "pending_review"]


def test_mixed_creative_behaviors(integration_db):
    with PerCreativeReviewEnv() as env:
        env.arrange()
        assert env.review(
            [
                "Banner Ad 300x250",
                "Video Ad [REJECT:missing captions]",
                "Native Ad Story",
            ]
        ) == ["approved", "rejected", "approved"]


def test_creative_without_test_instructions(integration_db):
    with PerCreativeReviewEnv() as env:
        env.arrange()
        assert env.review(["Spring Sale Banner", "Product Showcase Video"]) == ["approved", "approved"]
