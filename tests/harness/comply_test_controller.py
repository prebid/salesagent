"""ComplyTestControllerEnv -- integration environment for the sandbox-only ``comply_test_controller``.

The controller is wired only on a deployment that opts in (``src/compliance_testing``,
``src/core/tools/registry.py::_install_compliance_testing``), so it has no registry row in
the test process and no transport can reach it here. This env therefore drives the
implementation directly (``call_impl``) against a real database, and reads the seeded state
back through the SAME reads production serves: ``ProductUoW.list_offered`` plus the wire
conversion ``get_products`` uses, and the access-scoped account lookup.

Nothing external is patched: the controller writes only this seller's own tables.
"""

from __future__ import annotations

from typing import Any

from tests.harness._base import IntegrationEnv


class ComplyTestControllerEnv(IntegrationEnv):
    """A mock-adapter tenant that declares sandbox accounts, and its principal."""

    EXTERNAL_PATCHES: dict[str, str] = {}

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("tenant_id", "ctc_tenant")
        kwargs.setdefault("principal_id", "ctc_runner")
        kwargs.setdefault("ad_server", "mock")
        kwargs.setdefault("account_sandbox", True)
        super().__init__(**kwargs)

    def setup_caller(self, *, sandbox: bool = True) -> Any:
        """This env's tenant and principal, granted one account of the given mode. Returns the tenant.

        The controller refuses a caller holding no sandbox account (its live-mode gate), so
        every scenario needs a caller seeded one way or the other.
        """
        from tests.factories.account import seed_default_account

        tenant, _ = self.setup_default_data(account_sandbox=True)
        mode = "sandbox" if sandbox else "live"
        seed_default_account(
            self._tenant_id,
            self._principal_id,
            account_id=f"acct_caller_{mode}",
            natural_key=("caller.example", "caller-agency.example", sandbox),
        )
        self._commit_factory_data()
        return tenant

    def call_impl(self, scenario: str, params: dict[str, Any] | None = None) -> Any:
        from src.compliance_testing import ComplyTestControllerRequest, _comply_test_controller_impl

        self._commit_factory_data()
        payload: dict[str, Any] = {"scenario": scenario, "account": {"sandbox": True}}
        if params is not None:
            payload["params"] = params
        return _comply_test_controller_impl(
            req=ComplyTestControllerRequest.model_validate(payload), identity=self.identity
        )

    def offered_product(self, product_id: str) -> Any:
        """The product as ``get_products`` would serve it, or ``None`` when buyers are not offered it."""
        from src.core.database.repositories.uow import ProductUoW
        from src.core.product_conversion import convert_product_model_to_schema

        with ProductUoW(self._tenant_id) as uow:
            offered = uow.list_offered([product_id])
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
