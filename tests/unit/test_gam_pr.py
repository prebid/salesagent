"""The only supported PR booking contracts and the boundary around the live GAM client."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts.gam_pr import contract, replay, verify_target
from src.core.config import GamSuiteNetwork
from tests.helpers.bash_stubs import run_bash_with_stubs


def test_profiles_cover_both_booking_paths_and_mapping_fallback():
    cases = contract("inventory-profile")
    for approval in ("manual", "auto-approval"):
        for scenario in ("inventory-profile", "inventory-profile-wins"):
            assert cases.pop((scenario, approval)) == "4000002"
        assert cases.pop(("inventory-mappings", approval)) == "4000003"
    assert not cases, f"Unexpected inventory cases: {cases}"


def test_reject_unknown_suite():
    with pytest.raises(ValueError):
        contract("../tests")


def targeting(unit):
    return {"targetedAdUnits": [{"adUnitId": unit, "includeDescendants": True}]}


@pytest.mark.parametrize(
    "actual",
    [
        {},
        targeting("4000001"),
        {"targetedAdUnits": [{"adUnitId": "4000002", "includeDescendants": False}]},
        {**targeting("4000002"), "targetedPlacements": [{"placementId": "other"}]},
        {**targeting("4000002"), "excludedAdUnits": ["other"]},
    ],
)
def test_different_target_or_extra_inventory_fails(actual):
    with pytest.raises(ValueError):
        verify_target(actual, "4000002")


def network(*units):
    return GamSuiteNetwork("fake", "network", "advertiser", units)


@pytest.mark.parametrize("units", [(), ("first",), ("first", "first")])
def test_incomplete_network_never_books(units):
    with patch("tests.harness.gam_network.ConfiguredGamNetwork") as client, pytest.raises(ValueError):
        replay("inventory-profile", network(*units))
    client.assert_not_called()


@pytest.mark.parametrize(("suite", "target"), [("seller", "first"), ("inventory-profile", "second")])
def test_book_each_physical_target_only_once_and_archive(suite, target):
    with patch("tests.harness.gam_network.ConfiguredGamNetwork") as client:
        gam = client.return_value
        gam.line_item.return_value = {"targeting": {"inventoryTargeting": targeting(target)}}
        replay(suite, network("first", "second"))
        assert client.call_count == gam.book.call_count == gam.line_item.call_count == gam.archive.call_count == 1
        assert all(call.args[0].ad_unit_ids == (target,) for call in client.call_args_list)


@pytest.mark.parametrize("failure", ["booking", "readback"])
def test_partial_failure_archives_and_stops(failure):
    gam = MagicMock()
    if failure == "booking":
        gam.book.side_effect = ValueError("refused")
    else:
        gam.line_item.return_value = {"targeting": {"inventoryTargeting": targeting("first")}}
    with patch("tests.harness.gam_network.ConfiguredGamNetwork", return_value=gam), pytest.raises(ValueError):
        replay("inventory-profile", network("first", "second"))
    gam.book.assert_called_once_with(order_id="inventory-profile", line_items=[("target", (300, 250))])
    if failure == "booking":
        gam.line_item.assert_not_called()
    else:
        gam.line_item.assert_called_once_with("target")
    gam.archive.assert_called_once_with()


@pytest.mark.parametrize(
    ("role", "number", "state", "head", "allowed"),
    [
        ("maintain", "42", "open", "a" * 40, True),
        ("admin", "42", "open", "a" * 40, True),
        ("write", "42", "open", "a" * 40, False),
        ("maintain", "../42", "open", "a" * 40, False),
        ("maintain", "42", "closed", "a" * 40, False),
        ("maintain", "42", "open", "b" * 40, False),
        ("maintain", "42", "open", "a" * 8, False),
    ],
)
def test_dispatch_requires_a_maintainer_and_the_reviewed_open_head(tmp_path, role, number, state, head, allowed):
    script = Path(__file__).resolve().parents[2] / "scripts/ci/check-gam-pr.sh"
    result = run_bash_with_stubs(
        [str(script)],
        stub_dir=tmp_path / "bin",
        stubs={
            "gh": """#!/usr/bin/env bash
case "$2" in
    repos/prebid/salesagent/collaborators/reviewer/permission) echo "$ROLE" ;;
    repos/prebid/salesagent/pulls/42) echo "$RESPONSE" ;;
    *) exit 1 ;;
esac
"""
        },
        env={
            "GITHUB_ACTOR": "reviewer",
            "GITHUB_REPOSITORY": "prebid/salesagent",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            "PR_NUMBER": number,
            "REVIEWED_SHA": head,
            "SUITE": "inventory-profile",
            "ROLE": role,
            "RESPONSE": '{"state":"' + state + '","head":{"sha":"' + "a" * 40 + '"}}',
        },
    )
    assert (result.returncode == 0) == allowed, result.stderr
    assert (tmp_path / "summary").exists() == allowed
