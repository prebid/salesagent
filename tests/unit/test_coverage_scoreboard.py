"""``scripts/audit/coverage_scoreboard.py`` grades each feature scenario from measured outcomes.

The fixture under ``tests/fixtures/coverage_scoreboard`` holds one feature file with a
scenario per status, laid out the way a CI run uploads its artifacts: a shard's
unfiltered liveness session and collection manifest, the filtered ``bdd_e2e`` session
and manifest that carry the ``e2e_rest`` rows, and a stray ``-k`` session that must not
change any outcome. Every status the scoreboard can report is reached from that data,
so a change in how one is derived shows up here.
"""

from __future__ import annotations

import datetime
import json
import shutil
from pathlib import Path

import pytest

from scripts.audit import coverage_scoreboard as sb
from scripts.audit import run_identity, storyboard_runner_score
from tests._collection_manifest import IncompleteLivenessRun, ManifestNotFound
from tests.harness.admin_accounts import AdminTransport
from tests.harness.transport import Transport
from tests.helpers import adcp_pinned_schema
from tests.helpers.bdd_transport import NODEID_TRANSPORTS
from tests.helpers.run_identity_record import write_run_identity

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "coverage_scoreboard"
SHARD_SESSION = Path("bdd-shard-1-coverage") / "liveness-sessions" / "s1.json"
E2E_SESSION = Path("bdd-in-network-collection") / "innet_1" / "liveness-sessions" / "e2e.json"
E2E_MANIFEST = Path("bdd-in-network-collection") / "innet_1" / "collection-manifest" / "e2e.json"
NOW = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)


@pytest.fixture
def board() -> dict:
    return sb.build(
        FIXTURE / "repo",
        FIXTURE / "artifacts",
        commit="abc123",
        run_id="42",
        repository="prebid/salesagent",
        now=NOW,
    )


def _by_title(board: dict) -> dict[str, dict]:
    return {s["title"]: s for s in board["scenarios"]}


def test_every_status_is_derived_from_the_artifacts(board: dict) -> None:
    statuses = {title: s["status"] for title, s in _by_title(board).items()}
    assert statuses == {
        "Passes everywhere": "passing",
        "Passes in-process, xfails in-network": "partial",
        "Known gap on every transport": "xfail",
        "Has an unbound step": "dormant",
        "Has no harness": "dormant",
        "One example runs, one is parked": "partial",
        "Fails": "failing",
        "Collected but never run": "skipped",
        "No module binds it": "not_collected",
        "Has no identity tag": "untagged",
    }


def test_per_transport_outcomes_and_xfail_detail(board: dict) -> None:
    scenarios = _by_title(board)
    # The stray `-k green` session recorded an mcp and an e2e_rest failure; it is not the
    # in-network session, so it changes nothing.
    assert scenarios["Passes everywhere"]["transports"] == {"mcp": "passed", "rest": "passed"}
    split = scenarios["Passes in-process, xfails in-network"]
    # e2e_rest comes from the filtered bdd_e2e session, beside the shard's mcp row.
    assert split["transports"] == {"mcp": "passed", "e2e_rest": "xfailed"}
    assert (split["xfail_reason"], split["xfail_strict"]) == ("ledgered in-network", False)
    gap = scenarios["Known gap on every transport"]
    assert (gap["tag"], gap["transports"], gap["xfail_strict"]) == ("T-UC-900-gap", {"mcp": "xfailed"}, True)
    assert scenarios["Has no harness"]["xfail_strict"] is None
    # Selected but unrun on both the shard manifest and the in-network manifest.
    assert scenarios["Collected but never run"]["transports"] == {"mcp": "not_run", "e2e_rest": "not_run"}
    # The parked example is not dropped because its sibling on the same transport ran.
    assert scenarios["One example runs, one is parked"]["transports"] == {"mcp": "mixed"}
    assert scenarios["No module binds it"]["transports"] == {}


def test_feature_rollup_and_totals_count_every_scenario_once(board: dict) -> None:
    (feature,) = board["features"]
    assert feature["feature"] == "BR-UC-900-demo"
    assert feature["use_case"] == "BR-UC-900"
    assert feature["file"] == "tests/bdd/features/BR-UC-900-demo.feature"
    assert feature["scenarios"] == 10
    assert {status: feature[status] for status in sb.STATUS_IDS} == {
        **dict.fromkeys(sb.STATUS_IDS, 1),
        "partial": 2,
        "dormant": 2,
    }
    assert board["totals"] == {k: v for k, v in feature.items() if k in board["totals"]}


def test_header_links_the_run(board: dict) -> None:
    assert board["schema_version"] == sb.SCHEMA_VERSION
    assert board["generated_at"] == "2026-01-02T03:04:05Z"
    assert board["commit_url"] == "https://github.com/prebid/salesagent/commit/abc123"
    assert board["run_url"] == "https://github.com/prebid/salesagent/actions/runs/42"
    assert board["transports"] == ["e2e_rest", "mcp", "rest"]
    assert "storyboard" not in board


@pytest.mark.parametrize(
    ("feature", "expected"),
    [
        ("BR-UC-002-create-media-buy", "BR-UC-002"),
        ("BR-ADMIN-ACCOUNTS", "BR-ADMIN-ACCOUNTS"),
        ("BR-UC-GET-PRODUCTS-format-id-filter", "BR-UC-GET-PRODUCTS"),
        ("local-tls-ask", "local"),
    ],
)
def test_use_case_is_the_upper_case_prefix(feature: str, expected: str) -> None:
    assert sb.use_case(feature) == expected


def test_cli_writes_json_and_markdown(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert sb.main(["--repo", str(FIXTURE / "repo"), "--artifacts", str(FIXTURE / "artifacts"), "--out", str(out)]) == 0
    written = json.loads((out / "scoreboard.json").read_text(encoding="utf-8"))
    assert written["totals"]["scenarios"] == 10
    markdown = (out / "scoreboard.md").read_text(encoding="utf-8")
    assert "| BR-UC-900-demo | 10 | 1 | 2 | 2 | 1 | 1 | 1 | 1 | 1 | 0 |" in markdown


def test_no_liveness_sessions_is_refused(tmp_path: Path) -> None:
    """An empty artifact directory is a missing measurement, not a scoreboard of zeros."""
    with pytest.raises(IncompleteLivenessRun, match="nothing was measured"):
        sb.build(FIXTURE / "repo", tmp_path)


def test_a_shared_identity_tag_is_refused(tmp_path: Path) -> None:
    """Two scenarios on one @T-* tag would each show the pair's pooled outcome."""
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE / "repo", repo)
    feature = repo / sb.FEATURES_SUBDIR / "BR-UC-900-demo.feature"
    text = feature.read_text(encoding="utf-8")
    feature.write_text(text.replace("@T-UC-900-red\n", "@T-UC-900-green\n"), encoding="utf-8")
    with pytest.raises(ValueError, match="T-UC-900-green"):
        sb.feature_scenarios(repo)


def _copy_artifacts(tmp_path: Path, session: Path, edit) -> Path:
    """The fixture artifacts, with one liveness session or manifest rewritten by ``edit``."""
    artifacts = tmp_path / "artifacts"
    shutil.copytree(FIXTURE / "artifacts", artifacts)
    path = artifacts / session
    path.write_text(json.dumps(edit(json.loads(path.read_text(encoding="utf-8")))), encoding="utf-8")
    return artifacts


def _lose_worker(session: dict) -> dict:
    session["run"]["workers_missing"] = ["gw1"]
    return session


@pytest.mark.parametrize("not_wired_session", [SHARD_SESSION, E2E_SESSION], ids=["shard", "in-network"])
def test_not_wired_in_either_session_dominates_a_wired_observation(tmp_path: Path, not_wired_session: Path) -> None:
    """A shard's dormancy must survive a wired observation from another session."""
    artifacts = tmp_path / "artifacts"
    shutil.copytree(FIXTURE / "artifacts", artifacts)
    for session_path in (SHARD_SESSION, E2E_SESSION):
        path = artifacts / session_path
        session = json.loads(path.read_text(encoding="utf-8"))
        record = next(r for r in session["scenarios"] if r["scenario_id"] == "T-UC-900-split")
        record["harness_wired"] = session_path != not_wired_session
        for observation in record["observations"]:
            observation["outcome"] = "xfailed"
        path.write_text(json.dumps(session), encoding="utf-8")

    board = sb.build(FIXTURE / "repo", artifacts)
    assert _by_title(board)["Passes in-process, xfails in-network"]["status"] == "dormant"


@pytest.mark.parametrize("session", [SHARD_SESSION, E2E_SESSION], ids=["shard", "filtered-e2e"])
def test_a_session_that_lost_a_worker_is_refused(tmp_path: Path, session: Path) -> None:
    """A partial measurement would turn the lost worker's scenarios into not_collected."""
    with pytest.raises(IncompleteLivenessRun, match="gw1"):
        sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, session, _lose_worker))


def test_a_call_phase_skip_is_not_a_failure(tmp_path: Path) -> None:
    def skip_red(session: dict) -> dict:
        for record in session["scenarios"]:
            for obs in record["observations"]:
                if obs["outcome"] == "failed":
                    obs["outcome"] = "skipped"
        return session

    board = sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, SHARD_SESSION, skip_red))
    fails = _by_title(board)["Fails"]
    assert (fails["status"], fails["transports"]) == ("skipped", {"mcp": "skipped"})


def test_a_missing_collection_manifest_is_refused(tmp_path: Path) -> None:
    """Without it every collected-but-unrun scenario would read as not_collected."""
    artifacts = tmp_path / "artifacts"
    shutil.copytree(FIXTURE / "artifacts", artifacts)
    shutil.rmtree(artifacts / "bdd-shard-1-coverage" / "collection-manifest")
    with pytest.raises(ManifestNotFound):
        sb.build(FIXTURE / "repo", artifacts)


@pytest.fixture
def runs_by_start_time(tmp_path: Path) -> Path:
    runs = {name: tmp_path / "test-results" / name for name in ("311225_2359", "010126_0000", "020126_0000")}
    for run in runs.values():
        (run / "liveness-sessions").mkdir(parents=True)
        (run / "storyboard").mkdir()
        (run / "storyboard" / "summary_mcp.json").write_text(
            json.dumps({"passed": 7, "failed": 2, "skipped": 1, "storyboardsExecuted": ["one", "two"]}),
            encoding="utf-8",
        )
        write_run_identity(run)
    for name, started in (("311225_2359", "2025-12-31T23:59:00+00:00"), ("010126_0000", "2026-01-01T00:00:00+00:00")):
        meta = runs[name] / run_identity.IDENTITY_FILE
        meta.write_text(
            json.dumps({**json.loads(meta.read_text(encoding="utf-8")), "started_utc": started}), encoding="utf-8"
        )
    (runs["020126_0000"] / run_identity.IDENTITY_FILE).unlink()  # cannot be placed in time
    return tmp_path / "test-results"


def test_default_artifacts_are_the_newest_run_by_start_time(runs_by_start_time: Path) -> None:
    """Run names are day-first and mtimes move, so the run is chosen by meta.json started_utc."""
    assert run_identity.newest_run(runs_by_start_time, "liveness-sessions") == runs_by_start_time / "010126_0000"


def test_runner_score_build_selects_the_newest_run_by_start_time(runs_by_start_time: Path) -> None:
    repo = runs_by_start_time.parent
    result = storyboard_runner_score.build(repo, repo)
    assert result["run"] == "010126_0000"
    assert result["scores"] == [
        {"protocol": "mcp", "run": "010126_0000", "passed": 7, "failed": 2, "skipped": 1, "storyboards": 2}
    ]


def test_transport_order_follows_nodeid_transport_order() -> None:
    assert len(sb._TRANSPORT_ORDER) == len(set(sb._TRANSPORT_ORDER))
    assert sb._TRANSPORT_ORDER == (*NODEID_TRANSPORTS, "default")
    assert sb.sort_transports(["z_unknown", "default", "a_unknown", *NODEID_TRANSPORTS]) == [
        *NODEID_TRANSPORTS,
        "default",
        "a_unknown",
        "z_unknown",
    ]


def test_disagreeing_xfail_strictness_is_unknown(tmp_path: Path) -> None:
    def disagree(session: dict) -> dict:
        gap = next(r for r in session["scenarios"] if r["scenario_id"] == "T-UC-900-gap")
        gap["observations"][1]["strict"] = False
        return session

    board = sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, SHARD_SESSION, disagree))
    assert _by_title(board)["Known gap on every transport"]["xfail_strict"] is None


def test_every_dispatch_transport_is_read_from_a_nodeid() -> None:
    """A transport missing here is labelled ``default`` and its observations drop off the board."""
    assert {t.value for t in Transport} | {t.value for t in AdminTransport} <= set(NODEID_TRANSPORTS)


def _observation(session: dict, transport: str, nodeid: str, outcome: str) -> None:
    session["scenarios"].append(
        {
            "scenario_id": "T-UC-900-green",
            "steps_bound": True,
            "harness_wired": True,
            "observations": [
                {
                    "transport": transport,
                    "nodeid": nodeid,
                    "outcome": outcome,
                    "reason": None,
                    "reason_category": "live",
                    "steps_executed": True,
                }
            ],
        }
    )


def test_an_e2e_admin_failure_in_the_in_network_session_is_graded(tmp_path: Path) -> None:
    def admin_fails(session: dict) -> dict:
        _observation(session, "e2e_admin", "tests/bdd/test_demo.py::test_green[e2e_admin]", "failed")
        return session

    green = _by_title(sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, E2E_SESSION, admin_fails)))[
        "Passes everywhere"
    ]
    assert (green["status"], green["transports"]["e2e_admin"]) == ("failing", "failed")


def test_an_in_process_observation_in_the_in_network_session_is_refused(tmp_path: Path) -> None:
    """Only the whole-suite sessions measure in-process transports; a narrowed run cannot change them."""

    def mcp_fails(session: dict) -> dict:
        _observation(session, "mcp", "tests/bdd/test_demo.py::test_green[mcp]", "failed")
        return session

    with pytest.raises(IncompleteLivenessRun, match=r"\['mcp'\]"):
        sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, E2E_SESSION, mcp_fails))


def test_an_in_process_row_selected_by_the_in_network_manifest_is_refused(tmp_path: Path) -> None:
    def select_mcp(manifest: dict) -> dict:
        for row in manifest["rows"]:
            row["selected"] = True
        return manifest

    with pytest.raises(IncompleteLivenessRun, match=r"\['mcp'\]"):
        sb.build(FIXTURE / "repo", _copy_artifacts(tmp_path, E2E_MANIFEST, select_mcp))


def test_offered_is_derived_from_the_advertised_tools() -> None:
    advertised = sorted(sb.storyboard_coverage_map.ADVERTISED_TOOLS)
    assert sb.offering(None) == {"offered": True, "missing_tools": []}
    assert sb.offering([advertised[0], "not_a_tool"]) == {"offered": True, "missing_tools": ["not_a_tool"]}
    assert sb.offering(["not_a_tool", "nor_this"]) == {"offered": False, "missing_tools": ["nor_this", "not_a_tool"]}
    # The same rule the storyboard table gates on, not a restatement of it.
    gate = sb.storyboard_coverage_map.advertises_required_tools
    for tools in ([advertised[0], "not_a_tool"], ["not_a_tool", "nor_this"], []):
        assert sb.offering(tools)["offered"] is gate(set(tools), set(advertised))


def _is_pinned_adcp_task(tool: str) -> bool:
    """True when the pinned AdCP schema tree has a request schema for *tool*.

    ``adcp_pinned_schema.load`` raises on a bare name the spec defines in two
    categories (``list_creative_formats`` is in both ``creative/`` and
    ``media-buy/``), so ambiguity still counts as defined; only absence does not.
    """
    try:
        adcp_pinned_schema.load(f"{tool.replace('_', '-')}-request.json")
    except adcp_pinned_schema.PinnedSchemaError as exc:
        return "ambiguous" in str(exc)
    return True


def test_every_use_case_names_pinned_adcp_tasks() -> None:
    """A new BR-UC-* use case is triaged into the tools map, never defaulted to offered."""
    repo = Path(__file__).resolve().parents[2]
    use_cases = {
        sb.use_case(f.stem)
        for f in (repo / sb.FEATURES_SUBDIR).glob("*.feature")
        if sb.use_case(f.stem).startswith("BR-UC-")
    }
    tools = sb.use_case_tools(repo)
    assert sorted(use_cases - set(tools)) == [], f"add these to {sb.USE_CASE_TOOLS}"
    assert sorted(set(tools) - use_cases) == [], f"stale entries in {sb.USE_CASE_TOOLS}"
    unknown = sorted({name for names in tools.values() for name in names if not _is_pinned_adcp_task(name)})
    assert unknown == [], f"not AdCP tasks at the pinned spec: {unknown}"
    assert sb.offering(tools["BR-UC-002"])["offered"] is True
    assert sb.offering(tools["BR-UC-014"])["offered"] is False


@pytest.mark.parametrize(
    "body",
    ["use_cases:\n  BR-UC-019: []\n", "use_cases:\n  BR-UC-001: get_products\n", 'use_cases:\n  BR-UC-001: [""]\n'],
)
def test_a_malformed_tools_entry_is_refused(tmp_path: Path, body: str) -> None:
    (tmp_path / sb.USE_CASE_TOOLS).parent.mkdir(parents=True)
    (tmp_path / sb.USE_CASE_TOOLS).write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match="must list at least one tool name"):
        sb.use_case_tools(tmp_path)


def test_a_missing_tools_map_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="use-case-tools.yaml"):
        sb.use_case_tools(tmp_path)


def test_only_the_required_obligation_map_refuses_absence(tmp_path: Path) -> None:
    # One loader body; the optional maps keep reading an absent file as empty.
    assert sb.ledger.load_obligation_section(tmp_path, sb.USE_CASE_TOOLS, "use_cases", required=False) is None
    assert sb.ledger.load_issue_map(tmp_path) == {}
    assert sb.ledger.load_wireability(tmp_path) == {}
    assert sb.ledger.load_wireability_untriaged(tmp_path) == set()


def test_features_carry_their_offering(board: dict) -> None:
    # The fixture map lists BR-UC-900 with one tool no agent advertises.
    (row,) = [f for f in board["features"] if f["use_case"] == "BR-UC-900"]
    assert (row["offered"], row["missing_tools"]) == (False, ["not_a_tool"])


def test_declared_exclusions_leave_the_seller_backlog_but_keep_their_inventory(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE / "repo", repo)
    with (repo / sb.USE_CASE_TOOLS).open("a") as stream:
        stream.write("\n  BR-UC-901: [list_tasks]\n")
        stream.write("out_of_scope:\n  BR-UC-900: Other role\n  BR-UC-901: Previously unsupported\n")
    (repo / sb.FEATURES_SUBDIR / "BR-UC-901-tasks.feature").write_text(
        "Feature: Tasks\n  @T-UC-901-demo\n  Scenario: List tasks\n    When a buyer lists tasks\n"
    )
    report = sb.build(repo, FIXTURE / "artifacts")
    rows = _by_title(report)
    assert rows["No module binds it"]["status"] == "not_collected"
    assert rows["No module binds it"]["out_of_scope"] is True
    assert rows["Fails"]["out_of_scope"] is False
    assert rows["List tasks"]["out_of_scope"] is False
    assert rows["Fails"]["status"] == "failing"
    assert rows["List tasks"]["status"] == "not_collected"
    assert report["totals"]["not_collected"] == 2
    assert report["in_scope_totals"]["not_collected"] == 1
    assert report["in_scope_totals"]["scenarios"] == 10
    assert report["totals"]["out_of_scope"] == 1
    assert report["totals"]["scenarios"] == 11
    assert "Other role" in sb.render_markdown(report)


def test_current_seller_scope() -> None:
    repo = Path(__file__).resolve().parents[2]
    tools = sb.use_case_tools(repo)
    assert set(sb.scope_exclusions(repo, tools)) == {f"BR-UC-{n:03}" for n in (8, 20, 21, 24, 25)}
    assert sb.offering(tools["BR-UC-027"])["offered"]
