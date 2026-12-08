"""``scripts/audit/storyboard_scoreboard.py`` publishes the storyboard board from what a run measured.

The runner score and the roadmap are graded by their own tests; these pin what the board
adds on top: the skip-reason rollup, the per-area step dispositions read from the runner's
record, the build-next order, and that a run with no runner output publishes as
unmeasured rather than as zeros.

The roadmap is replaced by a fixed result here: its real ``build`` needs the pinned AdCP
bundle, and what is under test is how the board consumes a roadmap, not the roadmap.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.audit import storyboard_roadmap
from scripts.audit import storyboard_scoreboard as board_mod
from tests.helpers.run_identity_record import write_run_identity

NOW = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)


def _summary(passed: int, skipped_by_reason: dict[str, int]) -> dict[str, Any]:
    return {
        "passed": passed,
        "failed": 1,
        "skipped": sum(skipped_by_reason.values()),
        "storyboards_executed": ["capability_discovery", "media_buy_seller"],
        "skipped_by_reason": skipped_by_reason,
    }


def _record() -> dict[str, Any]:
    """A runner record, shaped as ``storyboard_run_<protocol>.json`` is."""

    def step(name: str, passed: bool, skip_reason: str | None = None) -> dict[str, Any]:
        s: dict[str, Any] = {"step": name, "task": name, "passed": passed}
        if skip_reason:
            s.update(skipped=True, skip_reason=skip_reason)
        return s

    return {
        "tracks": [
            {
                "track": "core",
                "label": "Core",
                "status": "partial",
                "scenarios": [
                    {
                        "scenario": "capability_discovery/discover",
                        "steps": [step("caps", True), step("schema", False)],
                    },
                    {
                        "scenario": "webhook_emission/requirement_unmet",
                        "steps": [step("Storyboard skipped: requires 'controller'", True)],
                    },
                ],
            },
            {
                "track": "media_buy",
                "label": "Media buy",
                "status": "pass",
                "scenarios": [
                    {
                        "scenario": "media_buy_seller/create",
                        "steps": [step("create", True), step("seed", True, "missing_test_controller")],
                    },
                    # A namespaced declared id: its own row, not merged into media_buy_seller.
                    {
                        "scenario": "media_buy_seller/invalid_transitions/cancel_twice",
                        "steps": [step("cancel", False)],
                    },
                ],
            },
        ]
    }


def _row(storyboard: str, *, scenarios=(), issues=(), failures=(), controller=False) -> dict[str, Any]:
    return {
        "storyboard": storyboard,
        "storyboard_id": Path(storyboard).stem.replace("-", "_"),
        "checks": {"field_present": 2, "response_schema": 1},
        "ledgered_failures": list(failures),
        "requires_controller": controller,
        "divergence": "DETERMINISTIC INJECTION" if controller else None,
        "coverage": "NOT-MEASURED",
        "scenarios": list(scenarios),
        "tracking_issues": list(issues),
        "tracking_coverage": "partial" if issues else "none",
        "tracking_note": "covers\n  part of it",
    }


ROADMAP = {
    "pinned_version": "3.2.7",
    "totals": {"on_path": 5},
    "rows": [
        _row("universal/untracked.yaml"),
        _row("universal/tracked.yaml", issues=[1512]),
        _row("universal/claimed.yaml", scenarios=["T-UC-001-x"]),
        _row("universal/controller.yaml", controller=True),
        _row("universal/failing.yaml", scenarios=["T-UC-002-y"], issues=[1859], failures=["step_a"]),
    ],
}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(storyboard_roadmap, "build", lambda repo, adcp: ROADMAP)
    run = tmp_path / "test-results" / "innet_010126_0000"
    (run / "storyboard").mkdir(parents=True)
    write_run_identity(run)
    reasons = {"mcp": {"missing_test_controller": 5, "not_applicable": 2}, "a2a": {"missing_test_controller": 4}}
    for protocol, by_reason in reasons.items():
        (run / "storyboard" / f"summary_{protocol}.json").write_text(
            json.dumps(_summary(10, by_reason)), encoding="utf-8"
        )
    (run / "storyboard" / "storyboard_run_mcp.json").write_text(json.dumps(_record()), encoding="utf-8")
    return tmp_path


def _build(repo: Path) -> dict[str, Any]:
    return board_mod.build(repo, repo, commit="abc123", run_id="42", repository="prebid/salesagent", now=NOW)


def test_stamp_matches_the_bdd_scoreboard(repo: Path) -> None:
    board = _build(repo)
    assert board["run_id"] == "42"
    assert board["run_url"] == "https://github.com/prebid/salesagent/actions/runs/42"
    assert board["commit_url"] == "https://github.com/prebid/salesagent/commit/abc123"
    assert board["generated_at"] == "2026-01-02T03:04:05Z"
    assert (board["adcp_version"], board["measured"], board["protocols"]) == ("3.2.7", True, ["a2a", "mcp"])


def test_skip_reasons_sum_the_runners_own_breakdown(repo: Path) -> None:
    assert _build(repo)["skip_reasons"] == [
        {
            "reason": "missing_test_controller",
            "description": board_mod.SKIP_REASONS["missing_test_controller"],
            "total": 9,
            "by_protocol": {"a2a": 4, "mcp": 5},
        },
        {
            "reason": "not_applicable",
            "description": board_mod.SKIP_REASONS["not_applicable"],
            "total": 2,
            "by_protocol": {"mcp": 2},
        },
    ]


def test_areas_group_step_dispositions_by_track_and_storyboard(repo: Path) -> None:
    areas = {a["track"]: a for a in _build(repo)["areas"]}
    core = areas["core"]
    assert core["label"] == "Core"
    # a2a left no record, so it is absent rather than zero.
    assert set(core["protocols"]) == {"mcp"}
    assert core["protocols"]["mcp"] == {
        "status": "partial",
        "passed": 1,
        "failed": 1,
        # The requirement_unmet marker is a skip of the whole storyboard, never a pass.
        "skipped": 1,
        "not_selected": 0,
        "skipped_by_reason": {"requirement_unmet": 1},
    }
    assert [s["storyboard_id"] for s in core["storyboards"]] == ["capability_discovery", "webhook_emission"]
    media = {s["storyboard_id"]: s["protocols"]["mcp"] for s in areas["media_buy"]["storyboards"]}
    assert media["media_buy_seller"]["skipped_by_reason"] == {"missing_test_controller": 1}
    assert (media["media_buy_seller"]["failed"], media["media_buy_seller/invalid_transitions"]["failed"]) == (0, 1)


def test_build_next_orders_failures_then_tracked_then_untracked_and_drops_ungradable(repo: Path) -> None:
    board = _build(repo)
    assert [(i["storyboard"], i["reason"]) for i in board["build_next"]] == [
        ("universal/failing.yaml", "failing"),
        ("universal/tracked.yaml", storyboard_roadmap.GAP_TRACKED),
        ("universal/untracked.yaml", storyboard_roadmap.GAP_UNTRACKED),
    ]
    items = {i["storyboard"]: i for i in board["roadmap"]["items"]}
    assert items["universal/controller.yaml"]["status"] == storyboard_roadmap.STATUS_UNGRADABLE
    assert items["universal/tracked.yaml"]["note"] == "covers part of it"
    assert items["universal/tracked.yaml"]["checks"] == 3


def test_gap_is_the_rule_the_roadmap_renders() -> None:
    assert storyboard_roadmap.gap(_row("a.yaml")) == storyboard_roadmap.GAP_UNTRACKED
    assert storyboard_roadmap.gap(_row("a.yaml", issues=[1])) == storyboard_roadmap.GAP_TRACKED
    assert storyboard_roadmap.gap(_row("a.yaml", scenarios=["T"], issues=[1])) is None


def test_a_run_without_runner_output_publishes_as_unmeasured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storyboard_roadmap, "build", lambda repo, adcp: ROADMAP)
    board = _build(tmp_path)
    assert (board["measured"], board["run"], board["scores"], board["areas"]) == (False, None, [], [])
    assert "NOT MEASURED" in board_mod.render_markdown(board)


def test_cli_writes_json_and_markdown(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert board_mod.main(["--repo", str(repo), "--adcp", str(repo), "--out", str(out), "--run-id", "42"]) == 0
    written = json.loads((out / "storyboard.json").read_text(encoding="utf-8"))
    assert written["schema_version"] == board_mod.SCHEMA_VERSION
    assert written["run_id"] == "42"
    markdown = (out / "storyboard.md").read_text(encoding="utf-8")
    assert "| Core | — | 1 / 1 / 1 |" in markdown  # a2a left no record
    assert "`universal/failing.yaml` (failing, 3 checks) — #1859" in markdown
