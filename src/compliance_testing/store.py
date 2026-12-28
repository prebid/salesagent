"""This seller's :class:`adcp.server.TestControllerStore`: one method per implemented scenario.

The SDK dispatcher (:mod:`src.compliance_testing.sdk`) validates the request against the
pinned schema, answers ``list_scenarios`` from the methods this class overrides, refuses
any other scenario with ``UNKNOWN_SCENARIO``, and turns a :class:`TestControllerError` into
the ControllerError branch. Each method writes through the repositories and units of work
production reads (:mod:`src.compliance_testing.seeding`, :mod:`src.compliance_testing.accounts`).

A store is built per request, after the controller's sandbox gate has resolved the account
the request targets, so every method acts on that account and nothing else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adcp.server import TestControllerError, TestControllerStore

from src.compliance_testing.accounts import seed_account
from src.compliance_testing.seeding import SEED_SCOPES, SeedOutcome, seed_pricing_option, seed_product
from src.core.resolved_identity import AccountIdentity

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


def _required(value: str | None, name: str) -> str:
    if not value:
        raise TestControllerError("INVALID_PARAMS", f"params.{name} required")
    return value


def _seeded(outcome: SeedOutcome) -> dict[str, Any]:
    return {"message": outcome.message}


class SalesAgentControllerStore(TestControllerStore):
    """The scenarios this seller implements, for one gated request.

    *account* is the sandbox account the request targets, or ``None`` for the bare
    ``{sandbox: true}`` assertion, which may discover but never write. *seed_scope* names
    the storyboard the request belongs to (:class:`src.compliance_testing.seeding.SeedScopes`).
    The ``context`` keyword every method declares is the SDK base signature's; this seller
    passes none, so the methods do not read it.
    """

    def __init__(self, account: AccountIdentity | None, seed_scope: str | None) -> None:
        self._account = account
        self._seed_scope = seed_scope

    def _writable(self, scenario: str) -> AccountIdentity:
        """The targeted account, after retiring the previous storyboard's seeds; ``FORBIDDEN`` with none."""
        if self._account is None:
            raise TestControllerError(
                "FORBIDDEN",
                f"{scenario} writes to an account: name the sandbox account (account_id, or brand and operator)",
            )
        SEED_SCOPES.enter(self._account.tenant_id, self._seed_scope)
        return self._account

    async def seed_product(
        self,
        fixture: dict[str, Any] | None = None,
        product_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_product")
        return _seeded(seed_product(identity, _required(product_id, "product_id"), fixture or {}))

    async def seed_pricing_option(
        self,
        fixture: dict[str, Any] | None = None,
        product_id: str | None = None,
        pricing_option_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_pricing_option")
        return _seeded(
            seed_pricing_option(
                identity,
                _required(product_id, "product_id"),
                _required(pricing_option_id, "pricing_option_id"),
                fixture or {},
            )
        )

    async def seed_account(
        self, account_id: str, fixture: dict[str, Any] | None = None, *, context: ToolContext | None = None
    ) -> dict[str, Any]:
        identity = self._writable("seed_account")
        return _seeded(seed_account(identity, _required(account_id, "account_id"), fixture or {}))
