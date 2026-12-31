"""The controller and the discovery it prepares must target the same account mode."""

import yaml

from tests.storyboard.sandbox_accounts import correct_sandbox_accounts


def test_controller_discovery_uses_sandbox_without_changing_the_grade(tmp_path):
    root = tmp_path / "protocols/media-buy/scenarios"
    root.mkdir(parents=True)
    expected = {}
    for name in (
        "measurement_accountability",
        "delivery_reporting",
        "billing_finality_delivery",
        "total_budget_redistribution",
    ):
        path = root / f"{name}.yaml"
        account = {"brand": {"domain": "acmeoutdoor.example"}, "operator": "pinnacle-agency.example"}
        step = {
            "id": "sync_account" if name == "total_budget_redistribution" else "sync_accounts",
            "sample_request": {"accounts": [account]},
            "validations": [{"check": "response_schema"}],
        }
        board = {"phases": [{"id": "setup", "steps": [step]}]}
        path.write_text(yaml.safe_dump(board))
        account["sandbox"] = True
        expected[path] = board
    correct_sandbox_accounts(tmp_path)
    correct_sandbox_accounts(tmp_path)
    for path, board in expected.items():
        assert yaml.safe_load(path.read_text()) == board


def test_storyboard_boundary_waits_for_each_reset():
    from tests.storyboard.catalog import catalog_boundaries

    resets = []
    with catalog_boundaries(resets.append) as boundary:
        for count, signal in enumerate((b"R", b"S"), start=1):
            boundary.sendall(signal)
            assert boundary.recv(1) == b"K"
            assert len(resets) == count
        assert resets == [False, True]


def test_missing_storyboard_hook_is_detected():
    import pytest

    from tests.storyboard.catalog import catalog_boundaries

    with pytest.raises(RuntimeError, match="No storyboard boundaries"):
        with catalog_boundaries(lambda seeded: None):
            pass


def test_security_boards_cannot_be_skipped_or_offset_by_other_passes():
    from tests.storyboard.security_checks import require_security_checks

    board = "comply_controller_mode_gate"
    summary = {"storyboards_executed": [board]}
    checks = [
        {
            "protocol": "mcp",
            "track": "security",
            "storyboard_id": board,
            "step_id": "deny_live_caller",
            "status": "fail",
            "reason": "accepted a live caller",
            "reason_kind": "assertion",
        }
    ]
    require_security_checks("mcp", summary, checks)
    assert {(c["storyboard_id"], c["step_id"]) for c in checks} == {
        (board, "deny_live_caller"),
        ("security_baseline", "required_execution"),
    }
    assert {(c["status"], c["reason_kind"]) for c in checks} == {("fail", "lost_pass")}
