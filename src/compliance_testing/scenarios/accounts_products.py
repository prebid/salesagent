"""Slice 1: ``seed_account``, ``seed_product`` and ``seed_pricing_option``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.compliance_testing.accounts import seed_account
from src.compliance_testing.scenarios._base import ScenarioBase, required, seeded
from src.compliance_testing.seeding import seed_pricing_option, seed_product

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class AccountsProductsScenarios(ScenarioBase):
    async def seed_product(
        self,
        fixture: dict[str, Any] | None = None,
        product_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_product")
        return seeded(seed_product(identity, required(product_id, "product_id"), fixture or {}))

    async def seed_pricing_option(
        self,
        fixture: dict[str, Any] | None = None,
        product_id: str | None = None,
        pricing_option_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_pricing_option")
        return seeded(
            seed_pricing_option(
                identity,
                required(product_id, "product_id"),
                required(pricing_option_id, "pricing_option_id"),
                fixture or {},
            )
        )

    async def seed_account(
        self, account_id: str, fixture: dict[str, Any] | None = None, *, context: ToolContext | None = None
    ) -> dict[str, Any]:
        identity = self._writable("seed_account")
        return seeded(seed_account(identity, required(account_id, "account_id"), fixture or {}))
