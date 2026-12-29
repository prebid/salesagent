"""Shared sandbox callers, clock and lock probes."""

from src.core.resolved_identity import AccountIdentity
from src.core.schemas import Account
from tests.factories.principal import PrincipalFactory


class _Clock:
    """A monotonic clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _caller(*, sandbox: bool, account_id: str = "acct_1", principal_id: str = "runner") -> AccountIdentity:
    return PrincipalFactory.make_account_identity(
        PrincipalFactory.make_identity(principal_id=principal_id, tenant_id="t1"),
        Account(account_id=account_id, name="Acme via Pinnacle", status="active", sandbox=sandbox),
    )


class _UntouchableLock:
    """A lock whose acquisition fails the test: proof the read never reached shared state."""

    def __enter__(self) -> None:
        raise AssertionError("the read took the directive lock")

    def __exit__(self, *exc: object) -> None:
        return None
