"""Seeded creative formats in the sandbox directive store: the production-safety guarantees for list_creative_formats.

``SandboxDirectives.seeded_creative_formats`` is read on every ``list_creative_formats`` call, so
what it promises is tested here with no database: a live or account-less caller lists nothing
seeded (even under its own key), the read touches no shared state for them, a seed is scoped to
one sandbox account, a diverging re-seed does not overwrite, and seeds expire.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.core.resolved_identity import AccountIdentity, PublicIdentity
from src.core.sandbox_directives import DIRECTIVE_TTL_SECONDS, SandboxDirectives, SeededFormat
from src.core.schemas import Account, Format
from tests.factories.principal import PrincipalFactory


def _caller(*, sandbox: bool, account_id: str = "acct_1") -> AccountIdentity:
    return PrincipalFactory.make_account_identity(
        PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1"),
        Account(account_id=account_id, name="Formats", status="active", sandbox=sandbox),
    )


def _seeded(format_id: str = "pagination_integrity_format_1", name: str = "Format A") -> SeededFormat:
    fmt = Format.model_validate(
        {"format_id": {"agent_url": "https://creative.adcontextprotocol.org", "id": format_id}, "name": name}
    )
    return SeededFormat(format=fmt, fixture={"name": name})


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_format_under_a_live_accounts_key_is_never_listed() -> None:
    """Same tenant, principal and account id; only the mode differs. The live caller lists nothing."""
    store = SandboxDirectives()
    store.seed_creative_format(_caller(sandbox=True), _seeded())
    assert store.seeded_creative_formats(_caller(sandbox=False)) == []
    assert [f.format_id.id for f in store.seeded_creative_formats(_caller(sandbox=True))] == [
        "pagination_integrity_format_1"
    ]


def test_a_live_account_cannot_be_given_a_format() -> None:
    with pytest.raises(ValueError, match="sandbox account"):
        SandboxDirectives().seed_creative_format(_caller(sandbox=False), _seeded())


class _UntouchableLock:
    def __enter__(self) -> None:
        raise AssertionError("the read took the directive lock")

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.mark.parametrize(
    "caller",
    [
        pytest.param(lambda: _caller(sandbox=False), id="live account"),
        pytest.param(lambda: PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1"), id="no account"),
        pytest.param(lambda: PrincipalFactory.make_public_identity(tenant_id="t1"), id="anonymous"),
    ],
)
def test_the_read_for_a_non_sandbox_caller_touches_no_shared_state(caller: Any) -> None:
    store = SandboxDirectives(clock=lambda: pytest.fail("the read consulted the clock"))
    store._lock = _UntouchableLock()  # type: ignore[assignment]
    identity: PublicIdentity = caller()
    assert store.seeded_creative_formats(identity) == []


def test_nothing_seeded_lists_nothing_for_a_sandbox_account() -> None:
    assert SandboxDirectives().seeded_creative_formats(_caller(sandbox=True)) == []


def test_a_format_is_scoped_to_one_account() -> None:
    store = SandboxDirectives()
    store.seed_creative_format(_caller(sandbox=True), _seeded())
    assert store.seeded_creative_formats(_caller(sandbox=True, account_id="acct_other")) == []


def test_a_read_does_not_consume_a_format() -> None:
    store = SandboxDirectives()
    store.seed_creative_format(_caller(sandbox=True), _seeded())
    store.seeded_creative_formats(_caller(sandbox=True))
    assert len(store.seeded_creative_formats(_caller(sandbox=True))) == 1


def test_an_equivalent_reseed_is_kept_and_a_diverging_one_is_not_stored() -> None:
    store = SandboxDirectives()
    assert store.seed_creative_format(_caller(sandbox=True), _seeded()) is None
    assert store.seed_creative_format(_caller(sandbox=True), _seeded()) == _seeded()
    previous = store.seed_creative_format(_caller(sandbox=True), _seeded(name="Renamed"))
    assert previous is not None and previous.fixture == {"name": "Format A"}
    assert [f.name for f in store.seeded_creative_formats(_caller(sandbox=True))] == ["Format A"]


def test_a_seeded_format_expires() -> None:
    clock = _Clock()
    store = SandboxDirectives(clock=clock)
    store.seed_creative_format(_caller(sandbox=True), _seeded())
    clock.now += DIRECTIVE_TTL_SECONDS + 1
    assert store.seeded_creative_formats(_caller(sandbox=True)) == []
    assert store.seed_creative_format(_caller(sandbox=True), _seeded(name="Renamed")) is None


def test_expired_formats_are_dropped_from_the_store() -> None:
    """Expiry bounds what the store holds, not only what it lists."""
    clock = _Clock()
    store = SandboxDirectives(clock=clock)
    for n in range(50):
        store.seed_creative_format(_caller(sandbox=True), _seeded(format_id=f"f{n}"))
    clock.now += DIRECTIVE_TTL_SECONDS + 1
    assert store.seeded_creative_formats(_caller(sandbox=True)) == []
    assert store._formats == {}
