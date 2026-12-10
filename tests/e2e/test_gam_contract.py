"""Paired vendor SOAP cases; the actual configured network is the second backend.

These do not grade an AdCP transport. The same callable and candidate expectation
run in tests/harness/test_gam_contract_cases.py against the stand-in. Raw outcomes
and original SDK sends stay separate from injected-fault evidence.
"""

from pathlib import Path

import pytest

from scripts.gam_prerequisites_check import check_suite_network
from src.core.config import GamSuiteNetwork, ToolingSettings
from tests.harness.gam_network import ConfiguredGamNetwork, configured_network
from tests.helpers.gam_contract import CASES, ContractCase, execute_case, record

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


@pytest.mark.parametrize("entity", ["user", "network"])
def test_reference_profile_is_independently_readable(entity: str) -> None:
    owner = ConfiguredGamNetwork(configured_network())
    if entity == "user":
        current = owner._service("UserService").getCurrentUser()
        reference = owner.directory_user()
        fields = ("id", "name", "email", "roleId", "roleName", "isActive", "isServiceAccount")
    else:
        service = owner._service("NetworkService")
        current = service.getCurrentNetwork()
        reference = owner.directory_network()
        fields = (
            "id",
            "displayName",
            "networkCode",
            "propertyCode",
            "timeZone",
            "currencyCode",
            "effectiveRootAdUnitId",
            "isTest",
        )
    observed, declared = record(current), record(reference)
    # A mismatch prints field names alone; the profile contains account metadata.
    mismatches = [key for key in fields if declared.get(key) is None or observed[key] != declared[key]]
    assert not mismatches, mismatches
