"""The sandbox directive store get_products reads: each production-safety guarantee, one test each.

``src/core/sandbox_directives.py`` is state on a production path, so what it promises is
tested here directly, with no database: a live or anonymous caller is never acted on (even
when a directive sits under its very key), its read costs nothing, a directive is scoped to
one sandbox account, and it is consumed once or expires. The writer-is-only-the-controller
guarantee is the ast-grep rule's, graded in ``test_architecture_compliance_testing_isolation.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from adcp.types import BuyingMode

from src.compliance_testing.sandbox_directives import (
    DIRECTIVE_TTL_SECONDS,
    GET_PRODUCTS,
    RejectedArm,
    SandboxDirectives,
    SeededFormat,
    SubmittedArm,
    UpstreamOutage,
)
from src.core.product_conversion import default_reporting_capabilities
from src.core.resolved_identity import AccountIdentity, PublicIdentity
from src.core.schemas import (
    Account,
    Format,
    GetProductsRejected,
    GetProductsRequest,
    GetProductsResponse,
    GetProductsResult,
    Product,
)
from src.core.tools._wire import to_wire
from tests.factories.principal import PrincipalFactory
from tests.helpers.adcp_factories import create_test_cpm_pricing_option, create_test_publisher_properties_by_tag

_REJECTED = RejectedArm(reason="The requested budget is below the minimum for this inventory.")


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


def _brief(mode: BuyingMode = BuyingMode.brief) -> GetProductsRequest:
    if mode == BuyingMode.wholesale:
        return GetProductsRequest(buying_mode=mode, brand={"domain": "acmeoutdoor.example"})
    return GetProductsRequest(buying_mode=mode, brief="Display advertising")


def test_a_directive_under_a_live_accounts_key_is_never_acted_on() -> None:
    """The reader decides on ``identity.in_sandbox`` first, so a live account is ignored even at a matching key.

    The live caller has the same tenant, principal and account id as the sandbox one that
    registered the directive; only the account's mode differs. It reads nothing, and the
    directive stays pending for the sandbox account.
    """
    store = SandboxDirectives()
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    assert store.take_get_products(_brief(), _caller(sandbox=False)) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _REJECTED


def test_a_live_account_cannot_be_given_a_directive() -> None:
    store = SandboxDirectives()
    with pytest.raises(ValueError, match="sandbox account"):
        store.force_get_products_arm(_caller(sandbox=False), _REJECTED)
    with pytest.raises(ValueError, match="sandbox account"):
        store.force_upstream_unavailable(_caller(sandbox=False), GET_PRODUCTS, UpstreamOutage(None, 60))


class _UntouchableLock:
    """A lock whose acquisition fails the test: proof the read never reached shared state."""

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
    """For every non-sandbox caller the read is one attribute check: no lock, no lookup, no clock."""
    store = SandboxDirectives(clock=lambda: pytest.fail("the read consulted the clock"))
    store._lock = _UntouchableLock()  # type: ignore[assignment]
    identity: PublicIdentity = caller()
    assert store.take_get_products(_brief(), identity) is None
    assert store.seeded_creative_formats(identity) == []


def test_a_directive_is_scoped_to_one_account_and_one_caller() -> None:
    store = SandboxDirectives()
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    assert store.take_get_products(_brief(), _caller(sandbox=True, account_id="acct_other")) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True, principal_id="someone_else")) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _REJECTED


def test_a_directive_is_consumed_once() -> None:
    store = SandboxDirectives()
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _REJECTED
    assert store.take_get_products(_brief(), _caller(sandbox=True)) is None


def test_a_directive_not_taken_in_time_expires() -> None:
    from src.compliance_testing.sandbox_directives import DIRECTIVE_TTL_SECONDS

    clock = _Clock()
    store = SandboxDirectives(clock=clock)
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    store.force_upstream_unavailable(_caller(sandbox=True), GET_PRODUCTS, UpstreamOutage(None, 60))
    clock.now += DIRECTIVE_TTL_SECONDS + 1
    assert store.take_get_products(_brief(), _caller(sandbox=True)) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True)) is None


def test_a_wholesale_request_does_not_consume_a_forced_arm() -> None:
    """get_products_async.yaml: "A buying_mode='wholesale' request ... MUST NOT consume this directive"."""
    store = SandboxDirectives()
    submitted = SubmittedArm(task_id="task_async_products_acme_q3")
    store.force_get_products_arm(_caller(sandbox=True), submitted)
    assert store.take_get_products(_brief(BuyingMode.wholesale), _caller(sandbox=True)) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == submitted


def test_a_refine_request_consumes_nothing() -> None:
    """get_products refuses ``refine``; that refusal must not eat a directive meant for the next brief."""
    store = SandboxDirectives()
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    store.force_upstream_unavailable(_caller(sandbox=True), GET_PRODUCTS, UpstreamOutage(None, 60))
    refine = GetProductsRequest.model_construct(buying_mode=BuyingMode.refine)
    assert store.take_get_products(refine, _caller(sandbox=True)) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _REJECTED


def test_the_same_task_id_can_be_armed_by_two_accounts():
    store = SandboxDirectives()
    arm = SubmittedArm(task_id="task_async_products_acme_q3")
    buyers = [_caller(sandbox=True, account_id=key) for key in ("first", "second")]
    for buyer in buyers:
        store.force_get_products_arm(buyer, arm)
    for buyer in buyers:
        assert store.take_get_products(_brief(), buyer) == arm


def test_a_forced_arm_is_taken_before_an_outage() -> None:
    store = SandboxDirectives()
    outage = UpstreamOutage(upstream_name="inventory-service", cache_age_seconds=60)
    store.force_upstream_unavailable(_caller(sandbox=True), GET_PRODUCTS, outage)
    store.force_get_products_arm(_caller(sandbox=True), _REJECTED)
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _REJECTED
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == outage


def _discovered(*products: Any) -> Any:
    async def discover(req: GetProductsRequest, identity: PublicIdentity) -> GetProductsResponse:
        return GetProductsResponse(products=list(products))

    return discover


def test_the_rejected_arm_is_a_business_rejection_with_no_success_fields() -> None:
    """get_products_rejected.yaml: status rejected, the reason and suggestions, and none of the success fields."""
    arm = RejectedArm(reason=_REJECTED.reason, suggestions=("Increase the campaign budget.",))
    answered = asyncio.run(arm.answer(_brief(), _caller(sandbox=True), _discovered()))
    wire = to_wire(answered)
    assert wire["status"] == "rejected"
    assert wire["reason"] == _REJECTED.reason
    assert wire["suggestions"] == ["Increase the campaign budget."]
    assert not {"products", "proposals", "errors", "cache_scope", "adcp_error"} & wire.keys()
    assert isinstance(GetProductsResult.revive(wire), GetProductsRejected)


def _product() -> Product:
    return Product(
        product_id="p_trail_display",
        name="Trail display",
        description="Display inventory",
        format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_banner_728x90"}],
        delivery_type="guaranteed",
        delivery_measurement={"provider": "test_provider", "notes": "Test measurement"},
        reporting_capabilities=default_reporting_capabilities(),
        pricing_options=[create_test_cpm_pricing_option(pricing_option_id="po-1", currency="USD", rate=10.0)],
        publisher_properties=[create_test_publisher_properties_by_tag(publisher_domain="test.com")],
    )


def test_an_outage_marks_a_populated_answer_stale() -> None:
    """stale-response-advisory.yaml: one STALE_RESPONSE in errors[] with served_from_cache and cache_age_seconds."""
    outage = UpstreamOutage(upstream_name="inventory-service", cache_age_seconds=60)
    answered = asyncio.run(outage.answer(_brief(), _caller(sandbox=True), _discovered(_product())))
    wire = to_wire(answered)
    assert [product["product_id"] for product in wire["products"]] == ["p_trail_display"]
    stale = wire["errors"][-1]
    assert stale["code"] == "STALE_RESPONSE"
    assert stale["field"] == "products"
    assert stale["details"] == {
        "served_from_cache": True,
        "cache_age_seconds": 60,
        "upstream": {"name": "inventory-service"},
    }


def test_an_outage_never_marks_an_empty_answer_stale() -> None:
    """STALE_RESPONSE: sellers "MUST emit STALE_RESPONSE ONLY when the response payload is non-empty"."""
    outage = UpstreamOutage(upstream_name=None, cache_age_seconds=60)
    answered = asyncio.run(outage.answer(_brief(), _caller(sandbox=True), _discovered()))
    assert to_wire(answered).get("errors") is None


@pytest.mark.parametrize(
    ("scenario", "params"),
    [
        ("force_get_products_arm", {"arm": "rejected", "reason": _REJECTED.reason}),
        ("force_upstream_unavailable", {"tool": "get_products", "upstream_name": "inventory-service"}),
    ],
)
def test_a_bare_assertion_registers_no_directive(
    monkeypatch: pytest.MonkeyPatch, scenario: str, params: dict[str, Any]
) -> None:
    """The store's write needs the account the gate resolved; ``{sandbox: true}`` names none."""
    from src.compliance_testing.scenarios import directives as directive_scenarios
    from src.compliance_testing.schemas import ComplyTestControllerRequest
    from src.compliance_testing.sdk import dispatch
    from src.compliance_testing.store import SalesAgentControllerStore

    store = SandboxDirectives()
    monkeypatch.setattr(directive_scenarios, "SANDBOX_DIRECTIVES", store)
    req = ComplyTestControllerRequest.model_validate(
        {"scenario": scenario, "params": params, "account": {"sandbox": True}}
    )
    result = asyncio.run(dispatch(SalesAgentControllerStore(None), req, sandbox=True))
    assert (result["success"], result["error"]) == (False, "FORBIDDEN")
    assert store._arms == {} and store._outages == {}


def _outage() -> UpstreamOutage:
    return UpstreamOutage(upstream_name="inventory-service", cache_age_seconds=60)


def test_a_caller_outage_applies_only_to_that_principals_sandbox_accounts() -> None:
    """A bare-assertion outage: the principal's sandbox account consumes it; nothing else ever sees it."""
    store = SandboxDirectives()
    store.force_upstream_unavailable_for_caller(
        PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1"), GET_PRODUCTS, _outage()
    )
    assert store.take_get_products(_brief(), _caller(sandbox=False)) is None
    assert (
        store.take_get_products(_brief(), PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1")) is None
    )
    assert store.take_get_products(_brief(), PrincipalFactory.make_public_identity(tenant_id="t1")) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True, principal_id="someone_else")) is None
    assert store.take_get_products(_brief(), _caller(sandbox=True, account_id="acct_any_sandbox")) == _outage()
    assert store.take_get_products(_brief(), _caller(sandbox=True)) is None


def test_an_account_outage_is_taken_before_a_caller_outage() -> None:
    store = SandboxDirectives()
    account_outage = UpstreamOutage(upstream_name="account-scoped", cache_age_seconds=5)
    store.force_upstream_unavailable_for_caller(
        PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1"), GET_PRODUCTS, _outage()
    )
    store.force_upstream_unavailable(_caller(sandbox=True), GET_PRODUCTS, account_outage)
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == account_outage
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _outage()


def test_a_bare_assertion_on_force_upstream_unavailable_registers_for_the_admitted_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one account-less scenario: a bare assertion the gate admitted writes a principal-keyed outage, in memory."""
    from src.compliance_testing.scenarios import directives as directive_scenarios
    from src.compliance_testing.schemas import ComplyTestControllerRequest
    from src.compliance_testing.sdk import dispatch
    from src.compliance_testing.store import SalesAgentControllerStore

    store = SandboxDirectives()
    monkeypatch.setattr(directive_scenarios, "SANDBOX_DIRECTIVES", store)
    caller = PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1")
    req = ComplyTestControllerRequest.model_validate(
        {
            "scenario": "force_upstream_unavailable",
            "params": {"tool": "get_products", "upstream_name": "inventory-service", "cache_age_seconds": 60},
            "account": {"sandbox": True},
        }
    )
    result = asyncio.run(dispatch(SalesAgentControllerStore(None, caller=caller), req, sandbox=True))
    assert result["success"] is True
    assert len(store._outages) == 1 and store._arms == {}
    assert store.take_get_products(_brief(), _caller(sandbox=True)) == _outage()


def test_a_bare_assertion_on_force_get_products_arm_still_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """force_get_products_arm takes an account, so slice 1's rule holds even with an admitted caller."""
    from src.compliance_testing.scenarios import directives as directive_scenarios
    from src.compliance_testing.schemas import ComplyTestControllerRequest
    from src.compliance_testing.sdk import dispatch
    from src.compliance_testing.store import SalesAgentControllerStore

    store = SandboxDirectives()
    monkeypatch.setattr(directive_scenarios, "SANDBOX_DIRECTIVES", store)
    caller = PrincipalFactory.make_identity(principal_id="runner", tenant_id="t1")
    req = ComplyTestControllerRequest.model_validate(
        {
            "scenario": "force_get_products_arm",
            "params": {"arm": "rejected", "reason": _REJECTED.reason},
            "account": {"sandbox": True},
        }
    )
    result = asyncio.run(dispatch(SalesAgentControllerStore(None, caller=caller), req, sandbox=True))
    assert (result["success"], result["error"]) == (False, "FORBIDDEN")
    assert store._arms == {} and store._outages == {}


def _seeded(format_id: str = "pagination_integrity_format_1", name: str = "Format A") -> SeededFormat:
    fmt = Format.model_validate(
        {"format_id": {"agent_url": "https://creative.adcontextprotocol.org", "id": format_id}, "name": name}
    )
    return SeededFormat(format=fmt, fixture={"name": name})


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
