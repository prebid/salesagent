"""The base every scenario mixin extends: the gated request's account, and the seed scope."""

from __future__ import annotations

from typing import Any

from adcp.server import TestControllerError, TestControllerStore

from src.compliance_testing.seeding import SEED_SCOPES, SeedOutcome
from src.core.resolved_identity import AccountIdentity, ResolvedIdentity


def required(value: str | None, name: str) -> str:
    """*value*, or ``INVALID_PARAMS`` naming the missing ``params`` field."""
    if not value:
        raise TestControllerError("INVALID_PARAMS", f"params.{name} required")
    return value


def seeded(outcome: SeedOutcome) -> dict[str, Any]:
    """The SeedSuccess body for *outcome*."""
    return {"message": outcome.message}


class ScenarioBase(TestControllerStore):
    """One gated request: the sandbox account it targets, and the storyboard it belongs to.

    *account* is the sandbox account the request targets, or ``None`` for the bare
    ``{sandbox: true}`` assertion, which may discover but never write. *seed_scope* names
    the storyboard the request belongs to (:class:`src.compliance_testing.seeding.SeedScopes`).

    Mixins under :mod:`src.compliance_testing.scenarios` extend this class and override the
    SDK's scenario methods; each method declares the SDK base signature's ``context`` keyword,
    which this seller passes none of, so the methods do not read it.
    """

    def __init__(
        self, account: AccountIdentity | None, seed_scope: str | None, *, caller: ResolvedIdentity | None = None
    ) -> None:
        self._caller = caller or account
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
