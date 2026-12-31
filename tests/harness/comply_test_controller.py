"""ComplyTestControllerEnv -- integration environment for the sandbox-only ``comply_test_controller``.

The opt-in wire tests install the registry. Creative sync uses the captured reference registry.
"""

from __future__ import annotations

import asyncio
from typing import Any

from tests.harness._base import IntegrationEnv
from tests.harness.delivery_poll import DeliveryDispatchMixin


class ComplyTestControllerEnv(DeliveryDispatchMixin, IntegrationEnv):
    """A mock-adapter tenant that declares sandbox accounts, and its principal."""

    MCP_TOOL = A2A_SKILL = "comply_test_controller"
    RESPONSE_MODEL = dict
    EXTERNAL_PATCHES: dict[str, str] = {"registry": "src.core.creative_agent_registry.get_creative_agent_registry"}

    def _configure_mocks(self) -> None:
        from tests.harness.creative_sync import HarnessCreativeAgentRegistry

        self.mock["registry"].return_value = HarnessCreativeAgentRegistry()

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

    def media_buy(self, media_buy_id: str) -> Any:
        """The stored media buy row's (status, account_id, package ids), or ``None`` when there is none."""
        from src.core.database.repositories.uow import MediaBuyUoW

        with MediaBuyUoW(self._tenant_id) as uow:
            assert uow.media_buys is not None
            buy = uow.media_buys.get_by_id(media_buy_id)
            if buy is None:
                return None
            packages = sorted(p.package_id for p in uow.media_buys.get_packages(media_buy_id))
            return (str(buy.status), buy.account_id, packages)

    def creative_status(self, creative_id: str) -> str | None:
        """The stored status of this env principal's creative, or ``None`` when there is none."""
        from src.core.database.repositories.uow import CreativeUoW

        with CreativeUoW(self._tenant_id) as uow:
            assert uow.creatives is not None
            creative = uow.creatives.get_by_id(creative_id, self._principal_id)
            return creative.status if creative is not None else None

    def publisher_selectors(self, product_id: str) -> list[dict[str, Any]]:
        """The ``core/publisher-property-selector.json`` documents the stored product sells."""
        from src.core.database.repositories.uow import ProductUoW

        with ProductUoW(self._tenant_id) as uow:
            assert uow.products is not None
            product = uow.products.get_by_id_with_pricing(product_id)
            assert product is not None
            return [selection.as_selector() for selection in product.publisher_selections]

    def reported_delivery(self, media_buy_id: str) -> Any:
        """The delivery report the mock ad server returns for *media_buy_id*, read as it reads it."""
        from src.core.database.repositories.uow import MediaBuyUoW

        with MediaBuyUoW(self._tenant_id) as uow:
            assert uow.delivery_simulations is not None
            return uow.delivery_simulations.load(media_buy_id)

    def assignments(self, media_buy_id: str) -> list[tuple[str, str, int, list[str] | None]]:
        """The stored creative assignments of *media_buy_id*: (package_id, creative_id, weight, placement_ids)."""
        from src.core.database.repositories.uow import MediaBuyUoW

        with MediaBuyUoW(self._tenant_id) as uow:
            assert uow.assignments is not None
            return sorted(
                (a.package_id, a.creative_id, a.weight, a.placement_ids)
                for a in uow.assignments.get_by_media_buy(media_buy_id)
            )

    def media_buy_state(self, media_buy_id: str) -> tuple[int, Any]:
        """The stored (revision, confirmed_at) of *media_buy_id*."""
        from src.core.database.repositories.uow import MediaBuyUoW

        with MediaBuyUoW(self._tenant_id) as uow:
            assert uow.media_buys is not None
            buy = uow.media_buys.get_by_id(media_buy_id)
            assert buy is not None
            return buy.revision, buy.confirmed_at
