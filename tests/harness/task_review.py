"""Task correlation over real create/update/workflow collaborators on every leg."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic, sleep
from typing import Any, Literal

from adcp.types import McpWebhookPayload
from anyio.from_thread import BlockingPortal, start_blocking_portal

from src.core.context_manager import get_context_manager
from src.core.database.models import (
    Account,
    AgentAccountAccess,
    AuditLog,
    Context,
    CreativeAssignment,
    IdempotencyAttempt,
    MediaBuy,
    MediaPackage,
    ObjectWorkflowMapping,
    PricingOption,
    Principal,
    Product,
    Tenant,
    WorkflowStep,
)
from tests.factories import (
    ContextFactory,
    ObjectWorkflowMappingFactory,
    PrincipalFactory,
    TenantFactory,
    WorkflowStepFactory,
)
from tests.factories.account import AccountFactory, AgentAccountAccessFactory
from tests.factories.core import tenant_virtual_host
from tests.factories.creative_asset import LIBRARY_IMAGE_FORMAT
from tests.factories.mint import mint_id
from tests.factories.request import (
    CreativeAssetRequestFactory,
    SyncCreativesRequestFactory,
    UpdateMediaBuyRequestFactory,
)
from tests.harness._mixins import LocalOriginMixin
from tests.harness.media_buy_create import RealMediaBuyCreateEnv
from tests.helpers.local_http_origin import OriginRequest


@dataclass
class TaskCallerSeed:
    """Actual seeded caller facts; credentials remain fixture-private."""

    tenant: Tenant
    principal: Principal
    account_id: str
    credential: dict[str, str] = field(repr=False)
    product_and_pricing: tuple[Product, PricingOption] | None = None


class TaskReviewEnv(RealMediaBuyCreateEnv):
    """Reuse row/origin setup and wire dispatch, with NO production collaborator patches.

    These sellers have no Slack destination and require review before booking.
    Their production Mock adapter, format lookup and ContextManager remain real.
    """

    def use_real_workflow_updates(self) -> None:
        """Refuse a route accidentally wired to production doubles or a fake DB."""
        assert self.use_real_db is True
        assert self.mock == {}

    def seed_account_task(
        self,
        *,
        tool_name: str,
        status: str,
        created_at: datetime,
        completed_at: datetime | None,
        request_data: dict[str, Any] | None = None,
        response_data: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        """A factory-owned task under this actual caller and selected account."""
        _, principal = self.setup_default_data()
        account = self.setup_default_account()
        step = WorkflowStepFactory(
            context=ContextFactory(principal=principal),
            tool_name=tool_name,
            owner="principal",
            status=status,
            created_at=created_at,
            completed_at=completed_at,
            request_data=request_data,
            response_data=response_data,
            error_message="Buyer input requested" if status == "requires_approval" else None,
        )
        ObjectWorkflowMappingFactory(
            step_id=step.step_id,
            object_type="account",
            object_id=account.account_id,
            action="account_scope",
        )
        return step.step_id, account.account_id

    def require_update_review(self) -> None:
        """Persist the adapter's real review policy for a pending-update witness."""
        from tests.factories.core import set_adapter_test_behavior

        set_adapter_test_behavior(self, self.tenant_id, manual_approval_required=True)

    def task_state(self, step_id: str) -> dict[str, object]:
        """Fresh durable task facts, including writes made by the live server."""
        self.get_session().expire_all()
        step = self.get_one(WorkflowStep, step_id=step_id)
        assert step is not None
        return {
            "status": step.status,
            "completed_at": step.completed_at,
            "response_data": deepcopy(step.response_data),
            "error_message": step.error_message,
            "transaction_details": deepcopy(step.transaction_details),
        }

    def omit_initial_status_with_cached_receipt(self, step_id: str, media_buy_id: str) -> None:
        """Model a pre-marker task, proving its original real reply is still retained."""
        step = self.get_one(WorkflowStep, step_id=step_id)
        buy = self.get_one(MediaBuy, tenant_id=self.tenant_id, media_buy_id=media_buy_id)
        cached = self.get_one(
            IdempotencyAttempt,
            tenant_id=self.tenant_id,
            principal_id=buy.principal_id,
            account_id=buy.account_id,
            idempotency_key=buy.idempotency_key,
        )
        assert cached is not None
        assert (
            cached.tool_name,
            cached.response_envelope["status"],
            cached.response_envelope["response"]["task_id"],
        ) == ("create_media_buy", "submitted", step_id)
        details = dict(step.transaction_details or {})
        assert details.pop("adcp_initial_response_status") == "submitted"
        step.transaction_details = details
        self.get_session().commit()

    def approve_task_by_id(self, step_id: str) -> Any:
        step = self.get_one(WorkflowStep, step_id=step_id)
        return self.admin_request(self.tenant_id, "POST", f"workflows/{step.context_id}/steps/{step_id}/approve")

    def revoke_task_account(self, account_id: str, retained_account_id: str) -> None:
        """Remove the real grant while retaining this same agent's other account."""
        facts = {"tenant_id": self.tenant_id, "principal_id": self._principal_id}
        grant = self.get_one(AgentAccountAccess, account_id=account_id, **facts)
        assert grant is not None
        assert self.get_one(AgentAccountAccess, account_id=retained_account_id, **facts) is not None
        self.get_session().delete(grant)
        self.get_session().commit()
        assert self.get_one(AgentAccountAccess, account_id=account_id, **facts) is None

    def absent_workflow_step_id(self) -> str:
        step_id = mint_id("absent-workflow-task")
        assert self.get_one(WorkflowStep, step_id=step_id) is None
        return step_id

    def absent_task_account_id(self) -> str:
        account_id = mint_id("absent-task-account")
        assert self.get_one(Account, tenant_id=self.tenant_id, account_id=account_id) is None
        return account_id

    def buy_state(self, media_buy_id: str) -> dict[str, object]:
        """Fresh resource, membership and actual Mock counterparty effect facts."""
        from src.adapters.mock_ad_server import MockAdServer

        self.get_session().expire_all()
        buy = self.get_one(MediaBuy, tenant_id=self.tenant_id, media_buy_id=media_buy_id)
        assert buy is not None
        packages = self.query(MediaPackage, media_buy_id=media_buy_id)
        assignments = self.query(CreativeAssignment, media_buy_id=media_buy_id)
        return {
            "buy": (buy.account_id, buy.revision, buy.budget, buy.name, deepcopy(buy.raw_request)),
            "packages": sorted((p.package_id, p.budget, deepcopy(p.package_config)) for p in packages),
            "assignments": sorted(
                (a.creative_id, a.package_id, a.weight, deepcopy(a.placement_ids), a.inline) for a in assignments
            ),
            "workflow": sorted(
                (m.step_id, m.action)
                for m in self.query(ObjectWorkflowMapping, object_type="media_buy", object_id=media_buy_id)
            ),
            "vendor": sorted(
                (a.log_id, a.operation, deepcopy(a.details))
                for a in self.query(AuditLog, tenant_id=self.tenant_id)
                if a.operation.startswith(f"{MockAdServer.adapter_name}.")
            ),
        }

    def creative_request(self, account_id: str, *, approval_mode: str) -> dict:
        """A factory-built creative against a real hosted catalog and approval policy."""
        tenant = self.get_one(Tenant, tenant_id=self.tenant_id)
        tenant.approval_mode = approval_mode
        self.get_session().commit()
        agent_url = self.host_reference_format(LIBRARY_IMAGE_FORMAT)
        creative = CreativeAssetRequestFactory.payload(
            creative_id=mint_id("task-scope-creative"),
            format_id={"id": LIBRARY_IMAGE_FORMAT, "agent_url": agent_url},
        )
        return SyncCreativesRequestFactory.payload(account={"account_id": account_id}, creatives=[creative])

    def seed_buyer_action_task(self, step_id: str, media_buy_id: str, question: str) -> str:
        step, context = self._task_parent(step_id)
        buyer = WorkflowStepFactory(
            context=context,
            step_id=step_id + "_buyer",
            tool_name=step.tool_name,
            owner="principal",
            status="requires_approval",
            request_data=step.request_data,
            error_message=question,
        )
        get_context_manager().link_workflow_to_object(
            step_id=buyer.step_id,
            object_type="media_buy",
            object_id=media_buy_id,
            action="create",
            tenant_id=self.tenant_id,
        )
        return buyer.step_id

    def _task_parent(self, step_id: str) -> tuple[WorkflowStep, Context]:
        step = self.get_one(WorkflowStep, step_id=step_id)
        context = self.get_one(Context, context_id=step.context_id)
        assert (context.tenant_id, context.principal_id) == (self.tenant_id, self._principal_id)
        return step, context

    def seed_processing_update(self, step_id: str, media_buy_id: str) -> str:
        """The actual update producer's initial row shape, before any submitted receipt.

        _update_media_buy_impl creates principal/in_progress with request_data and
        no response before processing the buy. This fixture captures that state;
        it does not pretend a buyer created generic automation or returned its ID.
        The explicit scope uses the real buy's canonical account, not a raw ref.
        """
        _, context = self._task_parent(step_id)
        buy = self.get_one(MediaBuy, tenant_id=self.tenant_id, media_buy_id=media_buy_id)
        assert buy.principal_id == self._principal_id
        processing = WorkflowStepFactory(
            context=context,
            tool_name="update_media_buy",
            owner="principal",
            status="in_progress",
            request_data=UpdateMediaBuyRequestFactory.payload(
                media_buy_id=media_buy_id,
                account={"account_id": buy.account_id},
                name="Update is still being processed",
            ),
            response_data=None,
        )
        get_context_manager().link_workflow_to_object(
            step_id=processing.step_id,
            object_type="account",
            object_id=buy.account_id,
            action="account_scope",
            tenant_id=self.tenant_id,
        )
        return processing.step_id

    def prepare_task_caller(self, scope: Literal["account", "principal", "tenant"], account_id: str) -> TaskCallerSeed:
        """Seed real access and credentials; never construct or substitute an identity."""
        tenant = self.get_one(Tenant, tenant_id=self.tenant_id)
        principal = self.get_one(Principal, tenant_id=self.tenant_id, principal_id=self._principal_id)
        if scope == "tenant":
            original_principal_id = principal.principal_id
            self.switch_tenant(mint_id("task-owner-tenant"))
            tenant = TenantFactory(
                tenant_id=self.tenant_id,
                virtual_host=tenant_virtual_host(self.tenant_id),
                auth_setup_mode=False,
                human_review_required=True,
            )
            token = mint_id("task-owner-credential")
            PrincipalFactory(tenant=tenant, principal_id=original_principal_id, token=token)
            # Same principal ID, distinct real token: tenant filtering must do real
            # work, and the globally unique token_hash must remain representable.
            tenant, principal, product, pricing = self.setup_media_buy_data()
            account = self.setup_default_account()
            return TaskCallerSeed(
                tenant, principal, account.account_id, self.credential(token=token), (product, pricing)
            )

        account = self.get_one(Account, tenant_id=self.tenant_id, account_id=account_id)
        assert account is not None
        if scope == "account":
            account = AccountFactory(tenant=tenant)
        else:
            assert scope == "principal"
            principal = PrincipalFactory(tenant=tenant)
            self.switch_principal(principal.principal_id)
        AgentAccountAccessFactory(tenant=tenant, principal=principal, account=account)
        return TaskCallerSeed(tenant, principal, account.account_id, self.credential())


class TaskReviewWebhookEnv(LocalOriginMixin, TaskReviewEnv):
    """Only callback cases acquire the existing real TLS receiver on every leg."""

    def _enter_post(self) -> None:
        super()._enter_post()
        self._lifetime = ExitStack()
        self._callback_outcomes: list[bool] = []
        self._notification_tasks: list[Any] = []
        self._notification_portal: BlockingPortal | None = None
        self._guard("task webhook async lifetime", self._lifetime.close)
        self._guard("task webhook queued I/O", self._settle_notifications)

    def _run_transport_coroutine(self, call: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        if self._notification_portal is None:
            self._notification_portal = self._lifetime.enter_context(start_blocking_portal())
            self._watch_notifications(self._notification_portal)
        return self._notification_portal.call(call)

    def get_rest_client(self) -> Any:
        client = super().get_rest_client()
        if client.portal is None:
            from tests.helpers.app_state import preserved_global_app_state

            self._lifetime.enter_context(preserved_global_app_state())
            self._lifetime.enter_context(client)
            self._notification_portal = client.portal
            self._watch_notifications(self._notification_portal)
        return client

    def _watch_notifications(self, portal: BlockingPortal) -> None:
        """Retain real task handles, including callbacks already finished before observation."""
        import asyncio
        import inspect

        from src.services.protocol_webhook_service import ProtocolWebhookService

        def watch() -> None:
            loop = asyncio.get_running_loop()
            previous = loop.get_task_factory()

            def observed_factory(owner: Any, coroutine: Any, **kwargs: Any) -> Any:
                task = (
                    previous(owner, coroutine, **kwargs)
                    if previous is not None
                    else asyncio.Task(coroutine, loop=owner, **kwargs)
                )
                if inspect.iscoroutine(coroutine) and coroutine.cr_code is ProtocolWebhookService.notify.__code__:
                    self._notification_tasks.append(task)
                return task

            loop.set_task_factory(observed_factory)
            self._lifetime.callback(portal.call, loop.set_task_factory, previous)

        portal.call(watch)

    def _settle_notifications(self) -> None:
        """Cancellation, failure or a timeout is never proof of legal silence."""
        import asyncio

        if self._notification_portal is None:
            return  # The e2e server owns its loop; its actual receipt is graded instead.

        async def settle() -> None:
            tasks = tuple(self._notification_tasks)
            self._callback_outcomes = []
            if not tasks:
                return
            done, pending = await asyncio.wait(tasks, timeout=5.0)
            assert len(pending) == 0, "queued task notification did not finish within five seconds"
            for task in done:
                assert task.cancelled() is False, "queued task notification was cancelled"
                delivered = task.result()
                self._callback_outcomes.append(delivered)
                assert delivered is True, "queued task notification failed to reach the healthy receiver"

        self._notification_portal.call(settle)

    def configure_inline_failure(self, failure: str) -> None:
        from tests.factories.core import set_adapter_test_behavior

        set_adapter_test_behavior(self, self.tenant_id, fail_on_create=failure == "failed")

    def replacement_creative_request(self, account: dict, format_id: dict) -> dict:
        return SyncCreativesRequestFactory.payload(
            account=account,
            creatives=[
                CreativeAssetRequestFactory.payload(creative_id=mint_id("webhook-replacement"), format_id=format_id)
            ],
        )

    def task_deliveries(self, task_id: str | None) -> list[tuple[OriginRequest, McpWebhookPayload]]:
        deliveries = [
            (request, McpWebhookPayload.model_validate(request.json())) for request in self.delivered_requests
        ]
        return [(request, event) for request, event in deliveries if task_id is None or event.task_id == task_id]

    def single_task_delivery(self, task_id: str) -> tuple[OriginRequest, McpWebhookPayload]:
        """One actual delivery after queued I/O and a bounded duplicate-observation window."""
        self.await_task_delivery(task_id)
        deliveries = self.observe_task_deliveries(task_id, timeout=1, wait_for_quiet=True)
        assert len(deliveries) == 1, "One task transition must have one logical notification"
        return deliveries[0]

    def await_task_delivery(self, task_id: str) -> list[tuple[OriginRequest, McpWebhookPayload]]:
        """Observe an asynchronous POST, with a five-second receiver deadline."""
        deliveries = self.observe_task_deliveries(task_id, timeout=5)
        assert deliveries, f"No actual HTTP task callback arrived for {task_id}"
        return deliveries

    def observe_task_deliveries(
        self, task_id: str | None, *, timeout: float, wait_for_quiet: bool = False
    ) -> list[tuple[OriginRequest, McpWebhookPayload]]:
        """One receiver wait for both positive delivery and bounded initial silence."""
        self._settle_notifications()
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            deliveries = self.task_deliveries(task_id)
            if deliveries and not wait_for_quiet:
                return deliveries
            sleep(0.02)
        return self.task_deliveries(task_id)
