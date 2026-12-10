"""The stand-in runs the same vendor case inputs and expectations as configured GAM."""

from pathlib import Path

import pytest

from tests.helpers.gam_contract import CASES, ContractCase, execute_case


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_stand_in_vendor_contract(case: ContractCase, request: pytest.FixtureRequest) -> None:
    report = Path(request.config.getoption("json_report_file") or "test-results/targeted.json")
    execute_case(case, live=False, destination=report.parent / "gam-contracts" / f"stand-in-{case.id}.json")
