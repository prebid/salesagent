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
from tests.unit._storyboard_guard_env import ADCP_HOME, REPO_ROOT, requires_pinned_bundle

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


def _summary(passed: int, skipped_by_reason: dict[str, int], failures: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "adcp_version": ROADMAP["pinned_version"],
        "sdk_version": "16.6.0",
        "passed": passed,
        "failed": len(failures),
        "failures": failures,
        "skipped": sum(skipped_by_reason.values()),
        "storyboards_executed": ["capability_discovery", "media_buy_seller"],
        "skipped_by_reason": skipped_by_reason,
    }


def _record() -> dict[str, Any]:
    """A runner record, shaped as ``storyboard_run_<protocol>.json`` is."""

    def step(name: str, passed: bool, skip_reason: str | None = None, error: str | None = None) -> dict[str, Any]:
        s: dict[str, Any] = {"step": name, "task": name, "passed": passed}
        if skip_reason:
            s.update(skipped=True, skip_reason=skip_reason)
        if error:
            s["error"] = error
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
            # Two storyboards the roadmap has no row for: the run's record still counts them.
            {
                "track": "accounts",
                "label": "Accounts",
                "status": "partial",
                "scenarios": [
                    {
                        "scenario": "account_change_feed/capability_unsupported",
                        "steps": [
                            step(
                                "Storyboard skipped: capability not supported by this agent",
                                True,
                                "capability_unsupported",
                                "Capability predicate `account.change_feed` not satisfied.",
                            )
                        ],
                    },
                    {"scenario": "oauth_setup/flow", "steps": [step("token", False, error="expected 401, got 200")]},
                ],
            },
        ],
        # The runner's per-file verdicts. security_baseline ran (passing), but its track
        # is not in tracks[]; a bundle of several storyboards says nothing about one.
        "bundle_results": [
            {"kind": "universal", "id": "security", "storyboard_ids": ["security_baseline"], "status": "passing"},
            {
                "kind": "universal",
                "id": "controller_mode",
                "storyboard_ids": ["comply_controller_mode_gate"],
                "status": "passing",
            },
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
    "pinned_version": "3.2.14",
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
    (root / "compliance" / "index.json").write_text(
        json.dumps({"adcp_version": ROADMAP["pinned_version"]}), encoding="utf-8"
    )
    contract.write_text(CONTRACT, encoding="utf-8")


def _fixed_roadmap(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Replace the roadmap; returns the liveness each call was handed."""
    seen: list[Any] = []

    def build(repo: Path, adcp: Path, *, liveness: Any = None) -> dict[str, Any]:
        seen.append(liveness)
        return ROADMAP

    monkeypatch.setattr(storyboard_roadmap, "build", build)
    return seen


def _write_run(root: Path, record: dict[str, Any]) -> None:
    """A run directory under *root*: both protocols' summaries, and *record* as mcp's runner record."""
    (root / ".storyboard-pass-floor").write_text(json.dumps({"a2a": 8, "mcp": 12}), encoding="utf-8")
    run = root / "test-results" / "innet_010126_0000"
    (run / "storyboard").mkdir(parents=True)
    write_run_identity(run)
    reasons = {
        "mcp": {"missing_test_controller": 5, "not_applicable": 2},
        "a2a": {"missing_test_controller": 4, "capability_profile_mismatch": 1},
    }
    failures = [
        {
            "storyboard_id": scenario["scenario"].rsplit("/", 1)[0],
            "track": track["track"],
            "step_id": step.get("step_id", step["step"]),
            "reason": step.get("error"),
            "reason_kind": "assertion",
        }
        for track in record["tracks"]
        for scenario in track["scenarios"]
        for step in scenario["steps"]
        if not step["passed"] and not step.get("skipped")
    ]
    for protocol, by_reason in reasons.items():
        (run / "storyboard" / f"summary_{protocol}.json").write_text(
            json.dumps(_summary(10, by_reason, failures if protocol == "mcp" else [])), encoding="utf-8"
        )
    (run / "storyboard" / "storyboard_run_mcp.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _fixed_roadmap(monkeypatch)
    _bundle(tmp_path)
    _write_run(tmp_path, _record())
    return tmp_path


def _build(repo: Path, **kwargs: Any) -> dict[str, Any]:
    return board_mod.build(repo, repo, commit="abc123", run_id="42", repository="prebid/salesagent", now=NOW, **kwargs)


def test_stamp_matches_the_bdd_scoreboard(repo: Path) -> None:
    board = _build(repo)
    assert board["run_id"] == "42"
    assert board["run_url"] == "https://github.com/prebid/salesagent/actions/runs/42"
    assert board["commit_url"] == "https://github.com/prebid/salesagent/commit/abc123"
    assert board["generated_at"] == "2026-01-02T03:04:05Z"
    assert (board["adcp_version"], board["measured"], board["protocols"]) == ("3.2.14", True, ["a2a", "mcp"])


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
        board_mod._count(storyboard_run_diff.StepCounts(), step)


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
    # Needs the controller, but the run has a record of it: the run's skip reason says
    # why it was not graded. No count, so nothing reads as "0 failed", and nothing to
    # disagree with although the ledger has an entry.
    controller = items["universal/controller.yaml"]
    assert (
        controller["status"],
        controller["run_failed"],
        controller["skip_reasons"],
        controller["ledger_disagrees"],
    ) == (board_mod.STATUS_NOT_RUN, None, {"missing_test_controller": 1}, None)
    assert items["universal/untracked.yaml"]["run_failed"] is None  # not run
    graded = items["media-buy/invalid-transitions.yaml"]
    assert (graded["measured_by"], graded["run_failed"]) == ("steps", 1)
    assert "comply_controller_mode_gate" not in {item["storyboard_id"] for item in board["roadmap"]["items"]}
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
    # A storyboard off the roadmap's path has an item from the run alone.
    oauth = next(i for i in board["roadmap"]["items"] if i["storyboard_id"] == "oauth_setup")
    assert (oauth["storyboard"], oauth["on_path"], oauth["status"], oauth["run_failed"], oauth["message"]) == (
        None,
        False,
        storyboard_roadmap.STATUS_FAILING,
        1,
        "expected 401, got 200",
    )
    assert (oauth["checks"], oauth["ledgered_failures"], oauth["ledger_disagrees"], oauth["gap"]) == (
        None,
        None,
        None,
        None,
    )
    # The roadmap's ledger count is kept, under its own name; "failing" is this run's,
    # off-path storyboards included.
    assert (board["roadmap"]["totals"]["failing"], board["roadmap"]["totals"]["ledgered_failing"]) == (2, 1)
    # Counted from the storyboards' controller gate, whatever the run did with them.
    assert board["roadmap"]["totals"]["ungradable"] == 1


def test_build_next_lists_run_failures_then_undeclared_capabilities(repo: Path) -> None:
    board = _build(repo)
    assert [(i["storyboard_id"], i["reason"], i["message"]) for i in board["build_next"]] == [
        # Failing in the run though the ledger has nothing; the ledgered row that passes
        # in the run is not listed at all, and neither is any BDD gap.
        ("media_buy_seller/invalid_transitions", storyboard_roadmap.STATUS_FAILING, None),
        ("oauth_setup", storyboard_roadmap.STATUS_FAILING, "expected 401, got 200"),
        (
            "account_change_feed",
            board_mod.SKIP_CAPABILITY_UNSUPPORTED,
            "Capability predicate `account.change_feed` not satisfied.",
        ),
    ]
    items = {i["storyboard"]: i for i in board["roadmap"]["items"]}
    assert items["universal/tracked.yaml"]["note"] == "covers part of it"
    assert items["universal/tracked.yaml"]["checks"] == 3


def test_bdd_gaps_list_every_row_no_live_scenario_grades(repo: Path) -> None:
    gaps = _build(repo)["bdd_gaps"]
    assert [(g["storyboard"], g["gap"]) for g in gaps] == [
        ("universal/tracked.yaml", storyboard_roadmap.GAP_TRACKED),
        ("universal/untracked.yaml", storyboard_roadmap.GAP_UNTRACKED),
        # Ungradable, and still a BDD gap.
        ("universal/controller.yaml", storyboard_roadmap.GAP_UNTRACKED),
        ("universal/claimed.yaml", storyboard_roadmap.GAP_NOT_LIVE),
        ("universal/unmeasured.yaml", storyboard_roadmap.GAP_NOT_MEASURED),
    ]
    assert gaps[2]["requires_controller"] is True
    assert gaps[0]["tracking_issues"] == [1512]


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
    # With no record of it, the controller gate decides.
    assert items["universal/controller.yaml"]["status"] == storyboard_roadmap.STATUS_UNGRADABLE
    assert board["build_next"] == []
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
    assert "- `media-buy/invalid-transitions.yaml` (failing) — #1900" in markdown
    assert "- `oauth_setup` (failing) — no issue: expected 401, got 200" in markdown
    assert "- untested_untracked (2): `universal/untracked.yaml`, `universal/controller.yaml`" in markdown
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


def _scenario(name: str, *steps: dict[str, Any]) -> dict[str, Any]:
    return {"scenario": name, "steps": list(steps)}


@requires_pinned_bundle
def test_the_board_ranks_the_runs_outcomes_over_the_real_roadmap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real ``storyboard_roadmap.build`` on the pinned bundle and this repo, with a small runner record.

    The run directory lives under *tmp_path*; the roadmap is built from the repository
    checkout, so the wrapper only points it there and passes ``liveness`` through.
    """
    real_build = storyboard_roadmap.build
    roadmaps: list[dict[str, Any]] = []

    def build_on_repo(repo: Path, adcp: Path, *, liveness: Any = None) -> dict[str, Any]:
        roadmaps.append(real_build(REPO_ROOT, adcp, liveness=liveness))
        return roadmaps[-1]

    monkeypatch.setattr(storyboard_roadmap, "build", build_on_repo)
    unsupported = "Capability predicate `reporting.core` not satisfied: agent did not declare support."
    record = {
        "tracks": [
            {
                "track": "core",
                "label": "Core",
                "status": "partial",
                "scenarios": [
                    # Gated by the classifier (requires_capability oauth.supported), failing here.
                    _scenario(
                        "oauth_setup/discovery",
                        {"step": "Discover", "step_id": "discover", "passed": False, "error": "got 404"},
                    ),
                    _scenario(
                        "reporting_core_declaration/capability_unsupported",
                        {
                            "step": "Storyboard skipped: capability not supported by this agent",
                            "step_id": "capability_unsupported",
                            "passed": True,
                            "skipped": True,
                            "skip_reason": "capability_unsupported",
                            "error": unsupported,
                        },
                    ),
                    # On the path, no BDD scenario claims it, and it passes.
                    _scenario(
                        "pagination_integrity/page",
                        {"step": "Page", "step_id": "page", "passed": True},
                    ),
                ],
            }
        ]
    }
    _write_run(tmp_path, record)

    def board(liveness: dict[str, Any] | None) -> dict[str, Any]:
        return board_mod.build(tmp_path, ADCP_HOME, liveness=liveness, now=NOW)

    unmeasured = board(None)
    assert {"universal/oauth-setup.yaml", "universal/reporting-core-declaration.yaml"} <= {
        g["storyboard"] for g in roadmaps[-1]["gated"]
    }
    assert [(i["storyboard_id"], i["reason"], i["message"]) for i in unmeasured["build_next"]] == [
        ("oauth_setup", storyboard_roadmap.STATUS_FAILING, "got 404"),
        ("reporting_core_declaration", board_mod.SKIP_CAPABILITY_UNSUPPORTED, unsupported),
    ]
    items = {i["storyboard_id"]: i for i in unmeasured["roadmap"]["items"]}
    assert (items["oauth_setup"]["on_path"], items["reporting_core_declaration"]["on_path"]) == (False, False)
    assert unmeasured["roadmap"]["totals"]["failing"] == 1
    passing = items["pagination_integrity"]
    assert (passing["status"], passing["coverage"]) == (
        storyboard_roadmap.STATUS_NO_FAILURES,
        storyboard_coverage_map.COVERAGE_NONE,
    )
    gaps = {g["storyboard_id"]: g["gap"] for g in unmeasured["bdd_gaps"]}
    assert gaps["pagination_integrity"] == storyboard_roadmap.GAP_TRACKED

    # The run's BDD liveness reaches the roadmap: a claimed storyboard goes from
    # NOT-MEASURED to LIVE and leaves the BDD gaps.
    claimed = items["capability_discovery"]
    assert claimed["coverage"] == storyboard_coverage_map.COVERAGE_NOT_MEASURED
    assert gaps["capability_discovery"] == storyboard_roadmap.GAP_NOT_MEASURED
    liveness = {
        s: {"scenario_id": s, "steps_bound": True, "ledgered": False, "marker_names": [s]} for s in claimed["scenarios"]
    }
    live = board(liveness)
    items = {i["storyboard_id"]: i for i in live["roadmap"]["items"]}
    assert items["capability_discovery"]["coverage"] == storyboard_coverage_map.COVERAGE_LIVE
    assert "capability_discovery" not in {g["storyboard_id"] for g in live["bdd_gaps"]}


def test_summary_failure_without_track_steps_ranks_first(repo: Path) -> None:
    run = next((repo / "test-results").glob("*/storyboard"))
    record = _record()
    record["bundle_results"][0]["status"] = "failing"
    (run / "storyboard_run_mcp.json").write_text(json.dumps(record), encoding="utf-8")
    path = run / "summary_mcp.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary["failures"] += [
        {
            "storyboard_id": "security_baseline",
            "step_id": "assertion",
            "track": "security",
            "reason": "security assertion failed",
            "reason_kind": "assertion",
        }
    ]
    summary["failed"] = len(summary["failures"])
    path.write_text(json.dumps(summary), encoding="utf-8")
    board = _build(repo)
    first = board["build_next"][0]
    assert first["storyboard_id"] == "security_baseline"
    assert first["message"] == "security assertion failed"
    assert (first["measured_by"], first["run_failed"]) == ("steps", 1)
    area = next(area for area in board["areas"] if area["track"] == "security")
    assert area["protocols"]["mcp"]["failed"] == 1
    assert area["storyboards"][0]["protocols"]["mcp"]["failed"] == 1
    assert board["roadmap"]["totals"]["failing"] == 3


def test_downloaded_scores_include_the_asserted_floor_and_versions(repo: Path) -> None:
    board = _build(repo)
    assert [
        (s["protocol"], s["passed"], s["pass_floor"], s["sdk_version"], s["spec_version"]) for s in board["scores"]
    ] == [("a2a", 10, 8, "16.6.0", "3.2.14"), ("mcp", 10, 12, "16.6.0", "3.2.14")]
    assert "| mcp | 10 | 12 | 16.6.0 | 3.2.14 |" in board_mod.render_markdown(board)


@pytest.mark.parametrize("floors", [None, {}, {"mcp": 5}, {"mcp": -1, "a2a": 8}, {"mcp": 4, "a2a": False}])
def test_scoreboard_refuses_missing_or_invalid_floors(repo: Path, floors: dict | None) -> None:
    path = repo / ".storyboard-pass-floor"
    if floors is None:
        path.unlink()
    else:
        path.write_text(json.dumps(floors), encoding="utf-8")
    with pytest.raises(storyboard_spec.StoryboardAuditError, match="storyboard-pass-floor"):
        _build(repo)


def test_scoreboard_refuses_a_different_grading_release(repo: Path) -> None:
    path = next(repo.glob("test-results/*/storyboard/summary_mcp.json"))
    data = json.loads(path.read_text())
    data["adcp_version"] = "3.2.7"
    path.write_text(json.dumps(data))
    with pytest.raises(storyboard_spec.StoryboardAuditError, match="3.2.7"):
        _build(repo)
