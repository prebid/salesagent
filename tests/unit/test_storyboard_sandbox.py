"""The controller and the discovery it prepares must target the same account mode."""

import yaml

from tests.storyboard.corrected_storyboards import correct_measurement_account


def test_measurement_uses_sandbox_without_changing_the_grade(tmp_path):
    path = tmp_path / "protocols/media-buy/scenarios/measurement_accountability.yaml"
    path.parent.mkdir(parents=True)
    account = {"brand": {"domain": "acmeoutdoor.example"}, "operator": "pinnacle-agency.example"}
    step = {
        "id": "sync_accounts",
        "sample_request": {"accounts": [account]},
        "validations": [{"check": "response_schema"}],
    }
    board = {"phases": [{"id": "discover_with_required_metrics", "steps": [step]}]}
    path.write_text(yaml.safe_dump(board))
    correct_measurement_account(tmp_path)
    correct_measurement_account(tmp_path)
    account["sandbox"] = True
    assert yaml.safe_load(path.read_text()) == board


def test_storyboard_boundary_waits_for_each_reset():
    import os

    from tests.storyboard.catalog import catalog_boundaries

    resets = []
    with catalog_boundaries(lambda: resets.append("reset")) as fd:
        for count in (1, 2):
            os.write(fd, b"R")
            assert os.read(fd, 1) == b"K"
            assert len(resets) == count


def test_missing_storyboard_hook_is_detected():
    import pytest

    from tests.storyboard.catalog import catalog_boundaries

    with pytest.raises(RuntimeError, match="No storyboard boundaries"):
        with catalog_boundaries(lambda: None):
            pass
