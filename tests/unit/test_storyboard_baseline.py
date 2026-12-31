"""Exercise the CI baseline against a real Git base and paired runner outputs."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts.ci import storyboard_baseline as gate

FLOOR = Path(".storyboard-pass-floor")
STEPS = Path("tests/storyboard/passing_steps.json")
PIN = Path(".storyboard-version")
VERSION = "3.2.14"
KEPT = "core::discovery/read::kept"


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def _record(protocol: str, *, count: int = 2, names: tuple[str, ...] = ("kept",), version: str = VERSION) -> None:
    # One aggregate pass has no step id. Skips can carry passed=true.
    steps = [{"step_id": name, "passed": True} for name in names]
    steps.extend(
        [
            {"step_id": "missing", "passed": True, "skipped": True, "skip_reason": "missing_tool"},
            {"step_id": "excluded", "passed": True, "selection_reason": "profile_excluded"},
            {"step_id": "gap", "passed": False},
        ]
    )
    common = {"adcp_version": version, "completeness": "complete", "agent_url": f"https://seller.test/{protocol}"}
    summary = {**common, "passed": count, "skipped": 1, "failed": 1}
    record = {
        **common,
        "summary": {"steps_passed": count, "steps_failed": 1, "steps_skipped": 1},
        "tracks": [{"track": "core", "scenarios": [{"scenario": "discovery/read", "steps": steps}]}],
    }
    Path(f"summary_{protocol}.json").write_text(json.dumps(summary))
    Path(f"storyboard_run_{protocol}.json").write_text(json.dumps(record))


def _commit() -> str:
    _git("add", str(PIN), str(FLOOR), str(STEPS))
    _git("-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-qm", "snapshot")
    return _git("rev-parse", "HEAD")


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.chdir(tmp_path)
    _git("init", "-q")
    PIN.write_text(VERSION + "\n")
    STEPS.parent.mkdir(parents=True)
    STEPS.write_text(json.dumps({"a2a": [KEPT], "mcp": [KEPT]}, indent=2) + "\n")
    FLOOR.write_text(json.dumps({"mcp": 2, "a2a": 2}, indent=2) + "\n")
    for protocol in ("mcp", "a2a"):
        _record(protocol)
    return _commit()


def test_existing_skips_and_gaps_leave_the_baseline_unchanged(base: str) -> None:
    assert gate.main([".", "--base", base]) == 0
    assert not _git("diff")


@pytest.mark.parametrize("count,names", [(3, ("kept",)), (2, ("kept", "new")), (3, ("kept", "new"))])
def test_improvements_must_be_recorded_and_survive_the_next_pr(base: str, count: int, names: tuple[str, ...]) -> None:
    _record("mcp", count=count, names=names)
    assert gate.main(["."]) == 1
    assert not _git("diff")
    assert gate.main([".", "--write"]) == 0
    assert json.loads(FLOOR.read_text()) == {"mcp": count, "a2a": 2}
    steps = json.loads(STEPS.read_text())
    assert steps["mcp"] == [f"core::discovery/read::{name}" for name in names]
    assert steps["a2a"] == [KEPT]
    assert gate.main([".", "--base", base]) == 0
    _commit()
    _record("mcp")
    assert gate.main([".", "--write"]) == 1
    assert not _git("diff")


@pytest.mark.parametrize("count,names", [(1, ("kept",)), (2, ("replacement",)), (3, ("replacement",))])
def test_pr_cannot_lower_the_floor_or_trade_away_a_pass(base: str, count: int, names: tuple[str, ...]) -> None:
    _record("a2a", count=count, names=names)
    FLOOR.write_text(json.dumps({"mcp": 2, "a2a": count}))
    STEPS.write_text(json.dumps({"mcp": [KEPT], "a2a": [f"core::discovery/read::{names[0]}"]}))
    _commit()
    assert gate.main([".", "--base", base, "--write"]) == 1
    assert not _git("diff")


def test_missing_base_is_not_a_new_release(base: str) -> None:
    _record("mcp", count=3)
    assert gate.main([".", "--base", "missing-commit", "--write"]) != 0
    assert not _git("diff")


def test_skipped_pass_with_unchanged_totals_fails(base: str, capsys: pytest.CaptureFixture[str]) -> None:
    record = Path("storyboard_run_mcp.json")
    data = json.loads(record.read_text())
    steps = data["tracks"][0]["scenarios"][0]["steps"]
    steps[0]["step_id"], steps[1]["step_id"] = steps[1]["step_id"], steps[0]["step_id"]
    record.write_text(json.dumps(data))
    assert gate.main([".", "--write"]) == 1
    assert f"mcp: lost pass {KEPT}" in capsys.readouterr().err
    assert not _git("diff")


def test_only_a_new_grading_pin_allows_reseeding_both_protocols(base: str) -> None:
    PIN.write_text("3.3.0\n")
    _record("mcp", count=1, names=("other",), version="3.3.0")
    assert gate.main([".", "--write"]) != 0  # A2A still on old release
    assert not _git("diff", "--", str(FLOOR), str(STEPS))
    _record("a2a", count=1, names=("other",), version="3.3.0")
    assert gate.main([".", "--write"]) == 0
    assert json.loads(FLOOR.read_text()) == {"mcp": 1, "a2a": 1}
    assert gate.main([".", "--base", base]) == 0


@pytest.mark.parametrize(
    "defect", ["missing", "incomplete", "mismatch", "zero", "empty", "duplicate", "unstable", "invalid"]
)
def test_partial_or_ambiguous_measurements_cannot_be_promoted(base: str, defect: str) -> None:
    _record("mcp", count=3)
    record = Path("storyboard_run_a2a.json")
    if defect == "missing":
        record.unlink()
    elif defect == "incomplete":
        record.write_text(record.read_text().replace("complete", "incomplete"))
    elif defect == "mismatch":
        _record("a2a", count=3)
        Path("summary_a2a.json").write_text(Path("summary_a2a.json").read_text().replace('"passed": 3', '"passed": 2'))
    elif defect == "zero":
        _record("a2a", count=0)
    elif defect == "empty":
        _record("a2a", names=())
    elif defect == "duplicate":
        _record("a2a", names=("kept", "kept"))
    elif defect == "unstable":
        record.write_text(record.read_text().replace('"step_id"', '"task"'))
    else:
        record.write_text("{")
    assert gate.main([".", "--write"]) != 0
    assert not _git("diff")
