"""``scripts/audit/storyboard_scoreboard.py`` publishes the storyboard board from what a run measured.

The runner score and the roadmap are graded by their own tests; these pin what the board
adds on top: the skip-reason rollup and its descriptions from the pinned contract, the
per-area step dispositions read from the runner's record, the status each storyboard
gets from THIS run (not the ledger), the build-next order, and that a run with no
runner output publishes as unmeasured rather than as zeros or as the ledger's verdict.

The roadmap is replaced by a fixed result here: its real ``build`` needs the pinned AdCP
bundle, and what is under test is how the board consumes a roadmap, not the roadmap.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.audit import storyboard_coverage_map, storyboard_roadmap, storyboard_run_diff, storyboard_spec
from scripts.audit import storyboard_scoreboard as board_mod
from tests.helpers.run_identity_record import write_run_identity

NOW = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)

#: Shaped as the pinned ``universal/runner-output-contract.yaml`` is: the block sits among
#: others, each reason's first paragraph is its definition, and the contract nests a
#: ``description`` note under ``reasons`` that is not a reason.
CONTRACT = """id: runner_output_contract
step_result:
  description: |
    Not this block.
skip_result:
  description: |
    Why a step was not run.
  reasons:
    not_applicable: |
      The item was selected for this run, but an
      applicability gate evaluated false.

      Observation exhaustion is distinct.
    missing_test_controller: |
      The storyboard requires comply_test_controller and the agent did not advertise it.
    description: |
      Runners MAY internally track narrower skip reasons.

selection_result:
  description: |
    Not this block either.
"""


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
                    # Ledgered as failing (see ROADMAP), but every step passes in this run.
                    {
                        "scenario": "capability_discovery/discover",
                        "steps": [step("caps", True), step("schema", True)],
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
                    # An ungradable storyboard the run reached: its steps are skips.
                    {
                        "scenario": "controller/seed",
                        "steps": [step("force", True, "missing_test_controller")],
                    },
                    # A namespaced declared id: its own row, not merged into media_buy_seller.
                    # Not ledgered, and it fails in this run.
                    {
                        "scenario": "media_buy_seller/invalid_transitions/cancel_twice",
                        "steps": [step("cancel", False)],
                    },
                ],
            },
        ],
        # The runner's per-file verdicts. security_baseline ran (passing), but its track
        # is not in tracks[]; a bundle of several storyboards says nothing about one.
        "bundle_results": [
            {"kind": "universal", "id": "security", "storyboard_ids": ["security_baseline"], "status": "passing"},
            {
                "kind": "protocol",
                "id": "index",
                "storyboard_ids": ["indexed_member", "media_buy_seller"],
                "status": "passing",
            },
        ],
    }


def _row(
    storyboard: str,
    *,
    storyboard_id: str | None = None,
    coverage: str = storyboard_coverage_map.COVERAGE_NONE,
    issues=(),
    failures=(),
    controller=False,
) -> dict[str, Any]:
    claimed = coverage != storyboard_coverage_map.COVERAGE_NONE
    return {
        "storyboard": storyboard,
        "storyboard_id": storyboard_id or Path(storyboard).stem.replace("-", "_"),
        "checks": {"field_present": 2, "response_schema": 1},
        "ledgered_failures": list(failures),
        "requires_controller": controller,
        "divergence": "DETERMINISTIC INJECTION" if controller else None,
        "coverage": coverage,
        "scenarios": ["T-UC-001-x"] if claimed else [],
        "tracking_issues": list(issues),
        "tracking_coverage": "partial" if issues else "none",
        "tracking_note": "covers\n  part of it",
    }


LIVE = storyboard_coverage_map.COVERAGE_LIVE

ROADMAP = {
    "pinned_version": "3.2.7",
    "totals": {"on_path": 11, "failing": 1},
    "rows": [
        _row("universal/untracked.yaml"),
        _row("universal/tracked.yaml", issues=[1512]),
        _row("universal/claimed.yaml", coverage=storyboard_coverage_map.COVERAGE_CLAIMED),
        _row("universal/unmeasured.yaml", coverage=storyboard_coverage_map.COVERAGE_NOT_MEASURED),
        _row("universal/controller.yaml", controller=True, failures=["force"]),
        # Run, by the runner's bundle verdict only; and one covered by a multi-storyboard bundle.
        _row("universal/security.yaml", storyboard_id="security_baseline", coverage=LIVE),
        _row("universal/indexed.yaml", storyboard_id="indexed_member", coverage=LIVE),
        # Ledgered and gradable, but the run only recorded its requirement_unmet skip marker.
        _row("universal/webhook-emission.yaml", coverage=LIVE, failures=["emit"]),
        # Ledgered, passes in the run.
        _row("universal/capability-discovery.yaml", coverage=LIVE, issues=[1859], failures=["schema"]),
        # Not ledgered, fails in the run.
        _row(
            "media-buy/invalid-transitions.yaml",
            storyboard_id="media_buy_seller/invalid_transitions",
            coverage=LIVE,
            issues=[1900],
        ),
    ],
}


def _bundle(root: Path) -> None:
    contract = root / "compliance" / storyboard_spec.RUNNER_OUTPUT_CONTRACT
    contract.parent.mkdir(parents=True, exist_ok=True)
    contract.write_text(CONTRACT, encoding="utf-8")


def _fixed_roadmap(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Replace the roadmap; returns the liveness each call was handed."""
    seen: list[Any] = []

    def build(repo: Path, adcp: Path, *, liveness: Any = None) -> dict[str, Any]:
        seen.append(liveness)
        return ROADMAP

    monkeypatch.setattr(storyboard_roadmap, "build", build)
    return seen


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _fixed_roadmap(monkeypatch)
    _bundle(tmp_path)
    run = tmp_path / "test-results" / "innet_010126_0000"
    (run / "storyboard").mkdir(parents=True)
    write_run_identity(run)
    reasons = {
        "mcp": {"missing_test_controller": 5, "not_applicable": 2},
        "a2a": {"missing_test_controller": 4, "capability_profile_mismatch": 1},
    }
    for protocol, by_reason in reasons.items():
        (run / "storyboard" / f"summary_{protocol}.json").write_text(
            json.dumps(_summary(10, by_reason)), encoding="utf-8"
        )
    (run / "storyboard" / "storyboard_run_mcp.json").write_text(json.dumps(_record()), encoding="utf-8")
    return tmp_path


def _build(repo: Path, **kwargs: Any) -> dict[str, Any]:
    return board_mod.build(repo, repo, commit="abc123", run_id="42", repository="prebid/salesagent", now=NOW, **kwargs)


def test_stamp_matches_the_bdd_scoreboard(repo: Path) -> None:
    board = _build(repo)
    assert board["run_id"] == "42"
    assert board["run_url"] == "https://github.com/prebid/salesagent/actions/runs/42"
    assert board["commit_url"] == "https://github.com/prebid/salesagent/commit/abc123"
    assert board["generated_at"] == "2026-01-02T03:04:05Z"
    assert (board["adcp_version"], board["measured"], board["protocols"]) == ("3.2.7", True, ["a2a", "mcp"])


def test_skip_reasons_are_described_by_the_pinned_contract(repo: Path) -> None:
    published = _build(repo)["skip_reasons"]
    assert [r["reason"] for r in published] == [
        "missing_test_controller",
        "not_applicable",
        "capability_profile_mismatch",
    ]
    rows = {r["reason"]: r for r in published}
    assert rows["missing_test_controller"] == {
        "reason": "missing_test_controller",
        "description": "The storyboard requires comply_test_controller and the agent did not advertise it.",
        "total": 9,
        "by_protocol": {"a2a": 4, "mcp": 5},
    }
    # The first paragraph, unwrapped.
    assert rows["not_applicable"]["description"] == (
        "The item was selected for this run, but an applicability gate evaluated false."
    )
    # A reason the contract does not define is published, undescribed.
    assert rows["capability_profile_mismatch"]["description"] is None


def test_the_contract_reader_takes_only_the_skip_result_reasons(tmp_path: Path) -> None:
    _bundle(tmp_path)
    assert set(storyboard_spec.skip_reasons(tmp_path / "compliance")) == {"not_applicable", "missing_test_controller"}
    with pytest.raises(storyboard_spec.StoryboardAuditError):
        storyboard_spec.skip_reasons(tmp_path / "missing")


@pytest.mark.parametrize(
    "body",
    [
        "skip_result:\n  reasons: [\n",  # unparseable YAML
        "skip_result:\n  - not_a_mapping\n",
        "skip_result:\n  reasons:\n    - not_a_mapping\n",
        "skip_result:\n",  # empty
        "step_result:\n  description: no skip_result here\n",
    ],
)
def test_a_malformed_contract_is_a_clean_error_not_a_traceback(tmp_path: Path, body: str) -> None:
    contract = tmp_path / "compliance" / storyboard_spec.RUNNER_OUTPUT_CONTRACT
    contract.parent.mkdir(parents=True)
    contract.write_text(body, encoding="utf-8")
    with pytest.raises(storyboard_spec.StoryboardAuditError, match="skip_result"):
        storyboard_spec.skip_reasons(tmp_path / "compliance")


def test_areas_group_step_dispositions_by_track_and_storyboard(repo: Path) -> None:
    areas = {a["track"]: a for a in _build(repo)["areas"]}
    core = areas["core"]
    assert core["label"] == "Core"
    # a2a left no record, so it is absent rather than zero.
    assert set(core["protocols"]) == {"mcp"}
    assert core["protocols"]["mcp"] == {
        "status": "partial",
        "passed": 2,
        "failed": 0,
        # The requirement_unmet marker is a skip of the whole storyboard, never a pass.
        "skipped": 1,
        "not_selected": 0,
        "skipped_by_reason": {"requirement_unmet": 1},
    }
    assert [s["storyboard_id"] for s in core["storyboards"]] == ["capability_discovery", "webhook_emission"]
    media = {s["storyboard_id"]: s["protocols"]["mcp"] for s in areas["media_buy"]["storyboards"]}
    assert media["media_buy_seller"]["skipped_by_reason"] == {"missing_test_controller": 1}
    assert (media["media_buy_seller"]["failed"], media["media_buy_seller/invalid_transitions"]["failed"]) == (0, 1)


def test_an_unknown_disposition_kind_is_refused() -> None:
    step = storyboard_run_diff.StepRecord("t", "T", None, "s/p", "x", "s", kind="graded_later")
    with pytest.raises(ValueError, match="graded_later"):
        board_mod._count(board_mod._empty_counts(), step)


def test_status_comes_from_the_run_and_the_ledger_is_published_beside_it(repo: Path) -> None:
    board = _build(repo)
    items = {i["storyboard"]: i for i in board["roadmap"]["items"]}
    passing = items["universal/capability-discovery.yaml"]
    assert (passing["status"], passing["run_failed"], passing["ledgered_failures"], passing["ledger_disagrees"]) == (
        storyboard_roadmap.STATUS_NO_FAILURES,
        0,
        1,
        True,
    )
    failing = items["media-buy/invalid-transitions.yaml"]
    assert (failing["status"], failing["run_failed"], failing["ledgered_failures"], failing["ledger_disagrees"]) == (
        storyboard_roadmap.STATUS_FAILING,
        1,
        0,
        True,
    )
    # The run has no step of it: not run, and nothing to disagree with.
    assert (items["universal/tracked.yaml"]["status"], items["universal/tracked.yaml"]["ledger_disagrees"]) == (
        board_mod.STATUS_NOT_RUN,
        None,
    )
    # Ungradable, and the run only skipped it: no count, so nothing reads as "0 failed",
    # and nothing to disagree with although the ledger has an entry.
    controller = items["universal/controller.yaml"]
    assert (controller["status"], controller["run_failed"], controller["ledger_disagrees"]) == (
        storyboard_roadmap.STATUS_UNGRADABLE,
        None,
        None,
    )
    assert items["universal/untracked.yaml"]["run_failed"] is None  # not run
    graded = items["media-buy/invalid-transitions.yaml"]
    assert graded["measured_by"] == "steps"
    # No step in the record, but the runner's one-storyboard bundle says passing.
    security = items["universal/security.yaml"]
    assert (security["status"], security["measured_by"], security["run_failed"], security["ledger_disagrees"]) == (
        storyboard_roadmap.STATUS_NO_FAILURES,
        "bundle",
        None,
        False,
    )
    # A bundle of several storyboards is not a verdict on any one of them.
    indexed = items["universal/indexed.yaml"]
    assert (indexed["status"], indexed["measured_by"]) == (board_mod.STATUS_NOT_RUN, None)
    # A skip marker is not a graded step: not run, no count, nothing to disagree with.
    webhook = items["universal/webhook-emission.yaml"]
    assert (webhook["status"], webhook["run_failed"], webhook["ledger_disagrees"]) == (
        board_mod.STATUS_NOT_RUN,
        None,
        None,
    )
    assert board["ledger_disagreements"] == [
        "universal/capability-discovery.yaml",
        "media-buy/invalid-transitions.yaml",
    ]
    # The roadmap's ledger count is kept, under its own name; "failing" is this run's.
    assert (board["roadmap"]["totals"]["failing"], board["roadmap"]["totals"]["ledgered_failing"]) == (1, 1)
    # Counted from the storyboards' controller gate, whatever the run did with them.
    assert board["roadmap"]["totals"]["ungradable"] == 1


def test_build_next_orders_run_failures_then_each_gap_kind_and_drops_ungradable(repo: Path) -> None:
    board = _build(repo)
    assert [(i["storyboard"], i["reason"]) for i in board["build_next"]] == [
        # Failing in the run though the ledger has nothing; the ledgered row that passes
        # in the run, with a live scenario, is not listed at all.
        ("media-buy/invalid-transitions.yaml", storyboard_roadmap.STATUS_FAILING),
        ("universal/tracked.yaml", storyboard_roadmap.GAP_TRACKED),
        ("universal/untracked.yaml", storyboard_roadmap.GAP_UNTRACKED),
        ("universal/claimed.yaml", storyboard_roadmap.GAP_NOT_LIVE),
        ("universal/unmeasured.yaml", storyboard_roadmap.GAP_NOT_MEASURED),
    ]
    items = {i["storyboard"]: i for i in board["roadmap"]["items"]}
    assert items["universal/tracked.yaml"]["note"] == "covers part of it"
    assert items["universal/tracked.yaml"]["checks"] == 3


def test_only_a_live_scenario_closes_a_gap() -> None:
    coverage = storyboard_coverage_map
    assert storyboard_roadmap.gap(_row("a.yaml")) == storyboard_roadmap.GAP_UNTRACKED
    assert storyboard_roadmap.gap(_row("a.yaml", issues=[1])) == storyboard_roadmap.GAP_TRACKED
    assert storyboard_roadmap.gap(_row("a.yaml", coverage=coverage.COVERAGE_CLAIMED, issues=[1])) == (
        storyboard_roadmap.GAP_NOT_LIVE
    )
    assert storyboard_roadmap.gap(_row("a.yaml", coverage=coverage.COVERAGE_NOT_MEASURED)) == (
        storyboard_roadmap.GAP_NOT_MEASURED
    )
    assert storyboard_roadmap.gap(_row("a.yaml", coverage=coverage.COVERAGE_LIVE)) is None


def test_a_run_without_runner_output_publishes_as_unmeasured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fixed_roadmap(monkeypatch)
    _bundle(tmp_path)
    board = _build(tmp_path)
    assert (board["measured"], board["run"], board["scores"], board["areas"]) == (False, None, [], [])
    # No failing tier: the ledgered row is not reported failing on the ledger's word.
    items = {i["storyboard"]: i for i in board["roadmap"]["items"]}
    assert items["universal/capability-discovery.yaml"]["status"] == board_mod.STATUS_NOT_MEASURED
    assert storyboard_roadmap.STATUS_FAILING not in {i["reason"] for i in board["build_next"]}
    assert board["ledger_disagreements"] == []
    assert board["roadmap"]["totals"]["failing"] is None
    markdown = board_mod.render_markdown(board)
    assert "NOT MEASURED" in markdown
    assert "no storyboard is listed as failing" in markdown


def test_cli_writes_json_and_markdown(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert board_mod.main(["--repo", str(repo), "--adcp", str(repo), "--out", str(out), "--run-id", "42"]) == 0
    written = json.loads((out / "storyboard.json").read_text(encoding="utf-8"))
    assert written["schema_version"] == board_mod.SCHEMA_VERSION
    assert written["run_id"] == "42"
    markdown = (out / "storyboard.md").read_text(encoding="utf-8")
    assert "| Core | — | 2 / 0 / 1 |" in markdown  # a2a left no record
    assert "`media-buy/invalid-transitions.yaml` (failing, 3 checks) — #1900" in markdown
    assert "disagree on whether these fail" in markdown
    assert f"1 of {len(ROADMAP['rows'])} on-path storyboards need `comply_test_controller`" in markdown


def test_cli_joins_the_runs_bdd_liveness(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fixed_roadmap(monkeypatch)
    records = {"T-UC-001-x": {"scenario_id": "T-UC-001-x"}}
    monkeypatch.setattr(board_mod, "read_liveness", lambda artifacts, repo: records)
    args = ["--repo", str(repo), "--adcp", str(repo), "--out", str(tmp_path / "out")]
    assert board_mod.main([*args, "--bdd-artifacts", str(tmp_path / "bdd")]) == 0
    assert board_mod.main(args) == 0
    assert seen == [records, None]
