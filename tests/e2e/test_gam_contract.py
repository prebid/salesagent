"""Paired vendor SOAP cases; the actual configured network is the second backend.

These do not grade an AdCP transport. The same callable and candidate expectation
run in tests/harness/test_gam_contract_cases.py against the stand-in. Raw outcomes
and original SDK sends stay separate from injected-fault evidence.
"""

from pathlib import Path

import pytest

from scripts.gam_prerequisites_check import check_suite_network
from src.core.config import GamSuiteNetwork, ToolingSettings
from tests.helpers.gam_contract import CASES, ContractCase, execute_case

pytestmark = pytest.mark.requires_gam


@pytest.fixture(scope="module", autouse=True)
def contract_preflight(gam_suite_network: GamSuiteNetwork) -> None:
    """The shared network fixture declares absent settings unsupported and rejects a partial configuration."""
    assert not ToolingSettings().gam_suite_preflight_skip, "contract evidence requires an actual preflight"
    assert check_suite_network(skip=False) == 0, "configured GAM preflight failed"


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_configured_vendor_contract(case: ContractCase, request: pytest.FixtureRequest) -> None:
    report = Path(request.config.getoption("json_report_file") or "test-results/e2e.json")
    execute_case(case, live=True, destination=report.parent / "gam-contracts" / f"live-{case.id}.json")
