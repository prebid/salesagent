"""ComplyTestControllerEnv -- integration environment for the sandbox-only ``comply_test_controller``.

The opt-in fixture installs the production registry row for wire tests.
Nothing external is patched: the controller writes only this seller's own tables.
"""

from __future__ import annotations

import asyncio
from typing import Any

from tests.harness._base import IntegrationEnv
from tests.harness._mixins import LocalOriginMixin


class ComplyTestControllerEnv(IntegrationEnv):
    """A mock-adapter tenant that declares sandbox accounts, and its principal."""

    MCP_TOOL = A2A_SKILL = "comply_test_controller"
    RESPONSE_MODEL = dict
    EXTERNAL_PATCHES: dict[str, str] = {}

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("tenant_id", "ctc_tenant")
        kwargs.setdefault("principal_id", "ctc_runner")
        kwargs.setdefault("ad_server", "mock")
        kwargs.setdefault("account_sandbox", True)
        super().__init__(**kwargs)

    #: The natural key of the account :meth:`setup_caller` grants, which :meth:`call_impl` targets.
    CALLER_BRAND = "caller.example"
    CALLER_OPERATOR = "caller-agency.example"

    def setup_caller(self, *, sandbox: bool = True) -> Any:
        """This env's tenant and principal, granted one account of the given mode. Returns the tenant.

        The controller acts only on a sandbox account the caller holds, so every scenario
        needs the caller to hold one. ``sandbox=False`` grants the LIVE account of the same
        brand and operator instead: the request's sandbox reference then names an account the
        caller does not hold, the shape ``comply-controller-mode-gate.yaml`` sends.
        """
        from tests.factories.account import seed_default_account

        tenant, _ = self.setup_default_data(account_sandbox=True)
        seed_default_account(
            self._tenant_id,
            self._principal_id,
            account_id=self.caller_account_id(sandbox),
            natural_key=(self.CALLER_BRAND, self.CALLER_OPERATOR, sandbox),
        )
        self._commit_factory_data()
        return tenant

    @staticmethod
    def caller_account_id(sandbox: bool) -> str:
        return f"acct_caller_{'sandbox' if sandbox else 'live'}"

    def call_impl(
        self,
        scenario: str,
        params: dict[str, Any] | None = None,
        *,
        account: dict[str, Any] | None = None,
        storyboard: str = "storyboard_a",
    ) -> Any:
        """Run *scenario* as the runner does: the caller's sandbox account, and a storyboard correlation id."""
        from src.compliance_testing import ComplyTestControllerRequest, _comply_test_controller_impl

        self._commit_factory_data()
        payload: dict[str, Any] = {
            "scenario": scenario,
            "account": account
            or {"brand": {"domain": self.CALLER_BRAND}, "operator": self.CALLER_OPERATOR, "sandbox": True},
            "context": {"correlation_id": f"{storyboard}--{scenario}"},
        }
        if params is not None:
            payload["params"] = params
        return asyncio.run(
            _comply_test_controller_impl(
                req=ComplyTestControllerRequest.model_validate(payload), identity=self.identity
            )
        )

    def assert_no_seed(self, account_id: str, product_id: str, pricing_option_id: str) -> None:
        """Unpriced products are invisible to discovery. Check storage directly."""
        from src.core.database.models import Account, PricingOption, Product

        assert not self.query(Account, tenant_id=self._tenant_id, account_id=account_id)
        assert not self.query(Product, tenant_id=self._tenant_id, product_id=product_id)
        assert not self.query(PricingOption, tenant_id=self._tenant_id, pricing_option_id=pricing_option_id)

    def assert_private_inventory(self, product_id: str) -> None:
        """Exercise discovery with a real second holder and with the owner's live account."""
        from src.core.resolved_identity import identity_of
        from src.core.schemas import GetProductsRequest
        from src.core.tools.products import _get_products_impl
        from tests.factories.account import seed_default_account

        tenant = self.setup_caller(sandbox=False)
        other = self.ensure_principal(tenant, principal_id="other_buyer")
        sandbox = self.caller_account_id(True)
        seed_default_account(self._tenant_id, other.principal_id, account_id=sandbox)
        self._commit_factory_data()

        def offered(principal_id: str, account_id: str) -> set[str]:
            identity = identity_of(self._tenant_id, principal_id, account_id)
            request = GetProductsRequest(brief="Display and video inventory", brand={"domain": self.CALLER_BRAND})
            result = asyncio.run(_get_products_impl(request, identity))
            return {product.product_id for product in result.products}

        assert product_id in offered(self._principal_id, sandbox)
        assert product_id not in offered(self._principal_id, self.caller_account_id(False))
        assert product_id not in offered(other.principal_id, sandbox)

    def is_offered(self, product_id: str) -> bool:
        """Whether ``get_products`` would offer *product_id*, without converting it (an unpriced row cannot be)."""
        from src.core.database.repositories.uow import ProductUoW

        with ProductUoW(self._tenant_id) as uow:
            return bool(uow.list_offered([product_id], sandbox_principal_id=self._principal_id))

    def offered_product(self, product_id: str) -> Any:
        """The product as ``get_products`` would serve it, or ``None`` when buyers are not offered it."""
        from src.core.database.repositories.uow import ProductUoW
        from src.core.product_conversion import convert_product_model_to_schema

        with ProductUoW(self._tenant_id) as uow:
            offered = uow.list_offered([product_id], sandbox_principal_id=self._principal_id)
            if not offered:
                return None
            return convert_product_model_to_schema(
                offered[0].product, "mock", publisher_properties=offered[0].publisher_properties
            )

    def accessible_account_ids(self) -> list[str]:
        """The accounts this env's principal may name, as the resolver's access check reads them."""
        from src.core.database.repositories.uow import AccountUoW

        with AccountUoW(self._tenant_id) as uow:
            assert uow.accounts is not None
            return uow.accounts.list_accessible_account_ids(self._principal_id)

    def open_task(self, *, status: str = "pending", tool_name: str = "create_media_buy", **step: Any) -> str:
        """A workflow step for *tool_name* in *status*, owned by this env's principal. Returns its task id.

        Its stored request names the caller's sandbox account, as a buyer's request does;
        ``request_data`` replaces that request. ``principal_id`` names another principal of
        this tenant to own it instead.
        """
        from tests.factories.principal import PrincipalFactory
        from tests.factories.workflow import ContextFactory, WorkflowStepFactory

        tenant, principal = self.setup_default_data(account_sandbox=True)
        owner_id = step.pop("principal_id", None)
        if owner_id is not None:
            principal = PrincipalFactory(tenant=tenant, principal_id=owner_id)
        step.setdefault("request_data", {"account": {"account_id": self.caller_account_id(True)}})
        task = WorkflowStepFactory(
            context=ContextFactory(
                principal=principal,
                account_id=step.pop("account_id", self.caller_account_id(True)),
                task_id=step.pop("task_id", None),
            ),
            status=status,
            tool_name=tool_name,
            **step,
        )
        self._commit_factory_data()
        return task.step_id

    def task_row(self, task_id: str) -> tuple[str, Any]:
        """``(status, response_data)`` of the stored workflow step *task_id*, whoever owns it."""
        from src.core.database.repositories.uow import WorkflowUoW

        with WorkflowUoW(self._tenant_id) as uow:
            assert uow.workflows is not None
            row = uow.workflows.get_by_step_id(task_id)
            assert row is not None, f"no workflow step {task_id}"
            return row.status, row.response_data

    def polled_task(self, task_id: str) -> Any:
        """The task as ``get_task_status`` with ``include_result`` serves it to this env's principal."""
        from adcp.types import AccountReferenceById

        from src.core.resolved_identity import with_account
        from src.core.schemas import GetTaskStatusRequest
        from src.core.tools.task_management import _get_task_status_impl

        scoped = with_account(self.identity, AccountReferenceById(account_id=self.caller_account_id(True)))
        req = GetTaskStatusRequest(task_id=task_id, include_result=True)
        return asyncio.run(_get_task_status_impl(req, scoped))

    def publisher_selectors(self, product_id: str) -> list[dict[str, Any]]:
        """The ``core/publisher-property-selector.json`` documents the stored product sells."""
        from src.core.database.repositories.uow import ProductUoW

        with ProductUoW(self._tenant_id) as uow:
            assert uow.products is not None
            product = uow.products.get_by_id_with_pricing(product_id)
            assert product is not None
            return [selection.as_selector() for selection in product.publisher_selections]


class ControllerWebhookEnv(LocalOriginMixin, ComplyTestControllerEnv):
    """Run completion delivery against the test buyer's HTTPS receiver."""

    def open_registered_task(self, *, task_id: str, media_buy_id: str) -> str:
        from src.core.context_manager import get_context_manager

        self.set_http_status(200)
        internal = self.open_task(
            task_id=task_id,
            request_data={"push_notification_config": {"url": self.webhook_url, "operation_id": "op_task_completion"}},
        )
        get_context_manager().link_workflow_to_object(
            internal, "media_buy", media_buy_id, action="create_media_buy", tenant_id=self._tenant_id
        )
        return internal
