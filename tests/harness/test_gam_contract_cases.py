"""The stand-in runs the same vendor case inputs and expectations as configured GAM."""

from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import pytest

from tests.helpers.gam_contract import CASES, ContractCase, GamContract, creative_updates, execute_case


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_stand_in_vendor_contract(case: ContractCase, request: pytest.FixtureRequest) -> None:
    report = Path(request.config.getoption("json_report_file") or "test-results/targeted.json")
    execute_case(case, live=False, destination=report.parent / "gam-contracts" / f"stand-in-{case.id}.json")


def test_unchanged_image_update_keeps_the_previous_write_second() -> None:
    seconds = count(1_800_000_000)
    network = GamContract(live=False, clock=lambda: datetime.fromtimestamp(next(seconds), UTC))
    creative_updates(network)
