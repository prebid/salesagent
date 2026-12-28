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
    ``{sandbox: true}`` assertion, which may discover but never write to an account.
    *caller* is the authenticated caller the gate admitted; only an account-less scenario
    reads it (:meth:`_bare_sandbox_caller`). *seed_scope* names
    the storyboard the request belongs to (:class:`src.compliance_testing.seeding.SeedScopes`).

    Mixins under :mod:`src.compliance_testing.scenarios` extend this class and override the
    SDK's scenario methods; each method declares the SDK base signature's ``context`` keyword,
    which this seller passes none of, so the methods do not read it.
    """

    def __init__(
        self, account: AccountIdentity | None, seed_scope: str | None, caller: ResolvedIdentity | None = None
    ) -> None:
        self._account = account
        self._seed_scope = seed_scope
        self._caller = caller

    def _bare_sandbox_caller(self, scenario: str) -> ResolvedIdentity:
        """The caller a bare ``{sandbox: true}`` assertion admitted, for a scenario whose signature has no account.

        The one exception to "a bare assertion never writes", and only for a scenario the SDK
        and the spec give no ``account`` parameter (``force_upstream_unavailable``): the
        controller's gate admitted the bare assertion because this caller holds a sandbox
        account and no live-mode signal applies (``controller._sandbox_gate``). What such a
        scenario writes is keyed on the caller's principal, in memory, and acted on only for
        that principal's sandbox accounts (:mod:`src.core.sandbox_directives`). ``FORBIDDEN``
        when the gate resolved no caller.
        """
        if self._caller is None:
            raise TestControllerError("FORBIDDEN", f"{scenario} needs a caller that holds a sandbox account")
        return self._caller

    def _writable(self, scenario: str) -> AccountIdentity:
        """The targeted account, after retiring the previous storyboard's seeds; ``FORBIDDEN`` with none."""
        if self._account is None:
            raise TestControllerError(
                "FORBIDDEN",
                f"{scenario} writes to an account: name the sandbox account (account_id, or brand and operator)",
            )
        from src.core.sandbox_directives import SANDBOX_DIRECTIVES

        SEED_SCOPES.enter(self._account.tenant_id, self._seed_scope)
        SANDBOX_DIRECTIVES.enter_format_scope(self._account, self._seed_scope)
        return self._account
