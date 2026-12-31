"""Check a PR's REST bookings and independently round-trip the same targets from main.

The candidate is untrusted. Only the job's success gates the live job. No candidate
files, pytest reports, API payloads or parameters cross that boundary.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.core.config import GamSuiteNetwork

_SELLER = "4000001"
_TAG = "T-UC-002-local-gam-"


def contract(suite: str) -> dict[tuple[str, str], str]:
    """The exact scenario and approval pairs required, and their synthetic ad units."""
    if suite == "seller":
        return {("order", ""): _SELLER, ("order-approved", ""): _SELLER}
    if suite == "inventory-profile":
        return {
            (scenario, approval): unit
            for scenario, unit in (
                ("inventory-profile", "4000002"),
                ("inventory-profile-wins", "4000002"),
                ("inventory-mappings", "4000003"),
            )
            for approval in ("auto-approval", "manual")
        }
    raise ValueError("Unknown GAM PR suite")


def verify_target(inventory: dict[str, Any], expected: str) -> None:
    if inventory != {"targetedAdUnits": [{"adUnitId": expected, "includeDescendants": True}]}:
        raise ValueError("Expected exactly the scenario's ad unit with descendants")


class Capture:
    """Observe the production adapter's call before the in-process seller is torn down."""

    def __init__(self, suite: str) -> None:
        self.pending = contract(suite)

    def pytest_runtest_makereport(self, item: Any, call: Any) -> None:
        if call.when != "call" or call.excinfo is not None:
            return
        ctx = item.funcargs["ctx"]
        if ctx["transport"].value != "rest":
            raise ValueError("Expected REST")
        example = item.callspec.params.get("_pytest_bdd_example", {})
        if example.get("kind") == "placement":
            return  # Checked by the PR's own Then, never booked on the suite network.
        (scenario,) = [m.name.removeprefix(_TAG) for m in item.iter_markers() if m.name.startswith(_TAG)]
        key = (scenario, example.get("approval", ""))
        (line,) = ctx["env"].gam_objects_sent("LineItemService", "createLineItems")
        verify_target(line["targeting"]["inventoryTargeting"], self.pending.pop(key))


def candidate(suite: str) -> int:
    """Runs inside the disposable, credential-free container only."""
    import pytest

    capture = Capture(suite)
    sys.path.insert(0, str(Path.cwd()))
    module, selection = {
        "seller": ("seller", _TAG + "order"),
        "inventory-profile": ("inventory_profile", _TAG + "inventory"),
    }[suite]
    result = pytest.main(
        [f"tests/bdd/test_local_gam_{module}.py", "-k", f"rest and not e2e and {selection}", "-p", "no:randomly"],
        plugins=[capture],
    )
    return int(result != 0 or bool(capture.pending))


def replay(suite: str, network: GamSuiteNetwork) -> None:
    """Book each distinct physical target once. Each scenario starts with the seller in slot zero."""
    from tests.harness.gam_network import ConfiguredGamNetwork

    slots = {0 if synthetic == _SELLER else 1 for synthetic in contract(suite).values()}
    units = network.ad_unit_ids
    if not units or (1 in slots and (len(units) < 2 or units[0] == units[1])):
        raise ValueError("Missing distinct ad units for the selected contract")
    for slot in sorted(slots):
        unit = units[slot]
        gam = ConfiguredGamNetwork(replace(network, ad_unit_ids=(unit,)))
        try:
            gam.book(order_id=suite, line_items=[("target", (300, 250))])
            inventory = gam.line_item("target")["targeting"]["inventoryTargeting"]
            verify_target(inventory, unit)
        finally:
            gam.archive()


if __name__ == "__main__":
    mode, suite = sys.argv[1:]
    if mode == "candidate":
        sys.exit(candidate(suite))
    if mode != "live":
        raise ValueError("Unknown mode")
    from tests.harness.gam_network import configured_network

    replay(suite, configured_network())
