"""The adcp SDK's comply_test_controller dispatcher, as this seller wires it (``src/compliance_testing/sdk.py``).

The SDK's own sandbox gate admits a request on weaker signals than this seller allows:
the wire's ``account.sandbox`` / ``context.sandbox`` flags or the ``ADCP_SANDBOX``
environment variable when no account resolved, and it answers ``PERMISSION_DENIED``, which
the pinned ControllerError ``error`` enum does not have, when the resolver raises. These
tests drive the real dispatcher and the real store with all three weaker signals present
and show none of them opens the gate: a live resolved account is ``FORBIDDEN`` for every
scenario name, and a bare assertion never writes. No database: every refusal here comes
before a store method touches one.

Spec: comply-test-controller.mdx, Sandbox gating and Error codes;
universal/comply-controller-mode-gate.yaml grades ``error: FORBIDDEN``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from adcp.server import TestControllerStore

from src.compliance_testing.controller import SCENARIOS
from src.compliance_testing.schemas import ComplyTestControllerRequest
from src.compliance_testing.sdk import dispatch
from src.compliance_testing.store import SalesAgentControllerStore

_PARAMS: dict[str, dict[str, Any]] = {
    "seed_product": {"product_id": "p1", "fixture": {"name": "P"}},
    "seed_pricing_option": {
        "product_id": "p1",
        "pricing_option_id": "cpm",
        "fixture": {"pricing_model": "cpm", "currency": "USD", "fixed_price": 5.0},
    },
    "seed_account": {"account_id": "a1", "fixture": {"brand": {"domain": "b.example"}, "operator": "o.example"}},
    "seed_creative": {"creative_id": "c1", "fixture": {"status": "approved"}},
    "seed_media_buy": {"media_buy_id": "mb1", "fixture": {"status": "active"}},
    "force_media_buy_purge": {"media_buy_id": "mb1"},
    "simulate_delivery": {"media_buy_id": "mb1", "impressions": 100},
    "force_creative_status": {"creative_id": "c1", "status": "approved"},
    "nonexistent_scenario": {},
}


def _run(scenario: str, *, sandbox: bool) -> dict[str, Any]:
    req = ComplyTestControllerRequest.model_validate(
        {
            "scenario": scenario,
            "params": _PARAMS.get(scenario, {}),
            # Every weaker admission signal the SDK knows, present at once.
            "account": {"sandbox": True},
            "context": {"sandbox": True, "correlation_id": "storyboard--step"},
        }
    )
    return asyncio.run(dispatch(SalesAgentControllerStore(None, "storyboard"), req, sandbox=sandbox))


@pytest.fixture(autouse=True)
def _sdk_env_fallback_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADCP_SANDBOX", "1")


@pytest.mark.parametrize("scenario", [*SCENARIOS, "force_creative_status", "nonexistent_scenario"])
def test_a_live_account_is_forbidden_whatever_the_wire_and_environment_say(scenario: str) -> None:
    result = _run(scenario, sandbox=False)
    assert (result["success"], result["error"]) == (False, "FORBIDDEN")


@pytest.mark.parametrize(
    "scenario",
    [
        "seed_product",
        "seed_pricing_option",
        "seed_account",
        "seed_creative",
        "seed_media_buy",
        "force_media_buy_purge",
        "simulate_delivery",
    ],
)
def test_a_bare_assertion_never_writes(scenario: str) -> None:
    result = _run(scenario, sandbox=True)
    assert (result["success"], result["error"]) == (False, "FORBIDDEN")
    assert "name the sandbox account" in result["error_detail"]


def test_an_unimplemented_scenario_is_a_coverage_gap() -> None:
    result = _run("force_creative_status", sandbox=True)
    assert (result["success"], result["error"]) == (False, "UNKNOWN_SCENARIO")


def test_the_advertised_scenarios_are_the_store_overrides() -> None:
    """The capability block and ``list_scenarios`` both come from the store's overrides."""
    req = ComplyTestControllerRequest.model_validate({"scenario": "list_scenarios", "account": {"sandbox": True}})
    listed = asyncio.run(dispatch(SalesAgentControllerStore(None, None), req, sandbox=True))
    overridden = {
        name
        for cls in SalesAgentControllerStore.__mro__[: SalesAgentControllerStore.__mro__.index(TestControllerStore)]
        for name in vars(cls)
        if not name.startswith("_")
    }
    assert listed == {"success": True, "scenarios": list(SCENARIOS)}
    assert set(SCENARIOS) == overridden
