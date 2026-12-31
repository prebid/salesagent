#!/usr/bin/env python3
"""The storyboard conformance board, published beside the BDD coverage scoreboard.

One JSON document answering "what does salesagent need to build next" from sources that
already exist, combined rather than re-derived:

* what a CI run MEASURED: the AdCP storyboard runner's own per-protocol score
  (``storyboard_runner_score.build``), every step's disposition in the runner's full
  record (``storyboard_run_diff.read``), and, with ``--bdd-artifacts``, the same
  run's BDD liveness (``coverage_scoreboard.read_liveness``);
* what the pinned spec grades and who tracks each gap: ``storyboard_roadmap.build``,
  which joins the pinned compliance tree, this repo's ``.feature`` files, the ledger and
  ``docs/test-obligations/storyboard-issue-map.yaml``;
* what each skip reason means: ``skip_result.reasons`` in the pinned runner-output
  contract (``storyboard_spec.skip_reasons``).

Report-only, like the Storyboard Conformance job it reads: nothing here gates a merge.

Output, under ``--out``:

``storyboard.json`` (``SCHEMA_VERSION`` 2)::

    schema_version  int
    generated_at, repository, commit, commit_url, run_id, run_url
                    the same stamp as scoreboard.json (run_identity.provenance)
    adcp_version    the pinned AdCP version the roadmap was graded against
    measured        false when the run left no runner record; scores/areas are then
                    empty and no storyboard is published as failing
    run             the test-results/<run> directory the scores came from, or null
    protocols       [str]
    scores          [{protocol, passed, failed, skipped, storyboards, skipped_by_reason}]
                    the runner's OWN counts, per protocol, plus pass_floor, spec_version and sdk_version
    skip_reasons    [{reason, description, total, by_protocol: {protocol: n}}]
                    the runner's skipped_by_reason, summed across protocols, largest
                    first; description is the contract's, null for a reason it lacks
    areas           [{track, label, protocols: {protocol: {status, passed, failed,
                      skipped, not_selected, skipped_by_reason}},
                      storyboards: [{storyboard_id, protocols: {protocol: {...}}}]}]
                    step dispositions from the runner's record, grouped by the runner's
                    track and the storyboard each scenario belongs to
    roadmap         {totals, items: [{storyboard, storyboard_id, status, measured_by,
                      run_failed, skip_reasons, message, ledger_disagrees, on_path,
                      checks, ledgered_failures, gap, divergence, coverage, scenarios,
                      tracking_issues, tracking_coverage, note}]}
                    one item per on-path storyboard (a roadmap row), then one per other
                    storyboard the runner's record has a step of (on_path false; the
                    roadmap fields are then null or empty). The run's outcome:
                    skip_reasons is {reason: skipped steps} across protocols, message
                    the runner's text from the first failed step, else from the first
                    other step that is not a pass. status comes from THIS run: failing
                    (a summary or step failure) or no_failures when it graded steps of the
                    storyboard; ungradable only when the run has no record of it and
                    ``storyboard_spec.requires_controller`` holds (its ``requires:``
                    gate names ``controller`` or a step calls comply_test_controller);
                    else not_measured (no runner record), no_failures by bundle, or
                    not_run (absent, or only skipped). measured_by is ``steps`` when
                    the run graded steps of it, ``bundle`` when the record carries none
                    but the runner's one-storyboard bundle_results says ``passing``,
                    else null. run_failed is the failure count, null unless
                    measured_by is ``steps``. The roadmap adds checks, ledger, BDD
                    coverage, issues and notes: ledgered_failures is the ledger's
                    count; ledger_disagrees is true when the ledger and the run differ
                    on whether the storyboard fails, null when measured_by is null or
                    the storyboard is off the path. totals are the roadmap's, except
                    failing, which counts this run's failing items on the path or not
                    (null when unmeasured), and two added counts: the roadmap's ledger
                    count as ledgered_failing, and ungradable, the on-path storyboards
                    that need comply_test_controller
    ledger_disagreements
                    [storyboard] every item whose ledger_disagrees is true
    build_next      the items to work on, each with ``reason``: this run's failures
                    (``failing``), then the storyboards the run skipped because
                    salesagent does not declare an optional capability
                    (``capability_unsupported``), each with the runner's message. A
                    storyboard the run graded with no failure is never listed.
    bdd_gaps        [{storyboard, storyboard_id, gap, checks, requires_controller,
                      tracking_issues}] every on-path storyboard no live BDD scenario
                    grades (storyboard_roadmap.gap), the rows storyboard_roadmap.render
                    lists, ungradable ones included: gaps an issue already tracks,
                    untracked ones, claims no live scenario grades, and claims whose
                    liveness was not measured.

Area counts are STEP dispositions, not the score: the runner's ``passed`` excludes
steps this walk sees (``storyboard_run_diff.runner_score`` says why), so the two are
published side by side and never summed into each other.

``storyboard.md`` — the runner score, the area table, the build-next list and the BDD gaps.

Usage::

    uv run python scripts/audit/storyboard_scoreboard.py --repo . --adcp "$ADCP_BUNDLE" \\
        --bdd-artifacts bdd-artifacts --out scoreboard --commit "$SHA" --run-id "$RUN_ID" \\
        --repository prebid/salesagent
"""

from __future__ import annotations

import argparse
import collections
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

from scripts.audit import (  # noqa: E402
    ledger,
    run_identity,
    storyboard_roadmap,
    storyboard_run_diff,
    storyboard_runner_score,
    storyboard_spec,
)
from scripts.audit.storyboard_run_diff import StepCounts, StoryboardOutcome  # noqa: E402

SCHEMA_VERSION = 2

#: Board-only states, beside the three ``storyboard_roadmap.status`` returns.
STATUS_NOT_MEASURED = "not_measured"
STATUS_NOT_RUN = "not_run"

#: The runner's ``skip_reason`` for a storyboard whose ``requires_capability`` salesagent
#: does not declare: an optional capability, listed in build_next after the failures.
SKIP_CAPABILITY_UNSUPPORTED = "capability_unsupported"

#: bdd_gaps order.
_GAP_ORDER = (
    storyboard_roadmap.GAP_TRACKED,
    storyboard_roadmap.GAP_UNTRACKED,
    storyboard_roadmap.GAP_NOT_LIVE,
    storyboard_roadmap.GAP_NOT_MEASURED,
)

Steps = dict[str, list[storyboard_run_diff.StepRecord]]
#: protocol -> storyboard_id -> the runner's one-storyboard ``bundle_results`` status.
Bundles = dict[str, dict[str, str]]

#: The one bundle status the board takes as a verdict when the record carries no step
#: of the storyboard. Other values (``partial``, ``not_applicable``) say nothing about
#: failures without the steps behind them.
_BUNDLE_PASSING = "passing"


def _count(counts: StepCounts, step: storyboard_run_diff.StepRecord) -> None:
    """Add one step's disposition to *counts*. Every kind is matched; a new one raises."""
    match step.kind:
        case storyboard_run_diff.PASSED:
            counts.passed += 1
        case storyboard_run_diff.FAILED:
            counts.failed += 1
        case storyboard_run_diff.NOT_SELECTED:
            counts.not_selected += 1
        case storyboard_run_diff.SKIP | storyboard_run_diff.SKIP_MARKER:
            # A skip marker is the runner declining the whole storyboard: a skip, never a pass.
            counts.skipped += 1
            reason = step.reason or "unspecified"
            counts.skipped_by_reason[reason] = counts.skipped_by_reason.get(reason, 0) + 1
        case _:
            raise ValueError(f"unknown step disposition kind {step.kind!r} in {step.key}")


def read_run(run: Path | None, protocols: list[str]) -> tuple[Steps, Bundles]:
    """Per protocol, the runner record's step records and its one-storyboard bundle verdicts.

    A protocol with no record is absent from both.
    """
    steps: Steps = {}
    bundles: Bundles = {}
    for protocol in protocols:
        record = storyboard_run_diff.record_for(run, protocol) if run is not None else None
        if record is not None:
            steps[protocol], bundles[protocol] = storyboard_run_diff.read(record)
    return steps, bundles


def build_areas(steps: Steps) -> list[dict[str, Any]]:
    """Per runner track, per storyboard: step dispositions for each protocol."""
    areas: dict[str, dict[str, Any]] = {}
    for protocol, records in steps.items():
        for step in records:
            area = areas.setdefault(
                step.track, {"track": step.track, "label": step.track_label, "protocols": {}, "storyboards": {}}
            )
            _, counts = area["protocols"].setdefault(protocol, (step.track_status, StepCounts()))
            _count(counts, step)
            storyboard = area["storyboards"].setdefault(
                step.storyboard_id, {"storyboard_id": step.storyboard_id, "protocols": {}}
            )
            _count(storyboard["protocols"].setdefault(protocol, StepCounts()), step)
    for area in areas.values():
        area["protocols"] = {
            p: {"status": status, **asdict(counts)} for p, (status, counts) in area["protocols"].items()
        }
        for story in area["storyboards"].values():
            story["protocols"] = {p: asdict(c) for p, c in story["protocols"].items()}
        area["storyboards"] = sorted(area["storyboards"].values(), key=lambda story: story["storyboard_id"])
    return sorted(areas.values(), key=lambda area: area["track"])


def _include_summary_failures(steps: Steps, protocol: str, failures: list[dict[str, Any]]) -> None:
    """Count failed steps once across track records and the same protocol's summary.

    A summary can include failures from omitted tracks. Match occurrences because
    repeated steps can share an ID and the summary does not name their phase.
    """
    recorded = collections.Counter(
        (step.track, step.storyboard_id, step.identity)
        for step in steps.get(protocol, [])
        if step.kind == storyboard_run_diff.FAILED
    )
    for failure in failures:
        track = failure["track"]
        storyboard_id = ledger.join_id(None, failure["storyboard_id"])
        identity = failure["step_id"]
        key = (track, storyboard_id, identity)
        if recorded[key]:
            recorded[key] -= 1
            continue
        steps.setdefault(protocol, []).append(
            storyboard_run_diff.StepRecord(
                track=track,
                track_label=track,
                track_status=None,
                scenario=storyboard_id,
                identity=identity,
                storyboard_id=storyboard_id,
                kind=storyboard_run_diff.FAILED,
                message=failure.get("reason"),
            )
        )


def run_outcomes(steps: Steps, bundles: Bundles) -> dict[str, StoryboardOutcome] | None:
    """Combine the graded steps and bundle verdicts across protocols."""
    outcomes: dict[str, StoryboardOutcome] = {}
    for protocol, verdicts in bundles.items():
        for key, status in verdicts.items():
            outcomes.setdefault(key, StoryboardOutcome()).bundle_status[protocol] = status
    for records in steps.values():
        for step in records:
            outcome = outcomes.setdefault(step.storyboard_id, StoryboardOutcome())
            if step.kind == storyboard_run_diff.FAILED and not outcome.counts.failed:
                outcome.message = step.message
            elif step.kind != storyboard_run_diff.PASSED and not outcome.message:
                outcome.message = step.message
            _count(outcome.counts, step)
    return outcomes if steps or outcomes else None


def build_skip_reasons(scores: list[dict[str, Any]], contract: dict[str, str]) -> list[dict[str, Any]]:
    """The runner's ``skipped_by_reason``, one row per reason, largest total first.

    ``description`` is the pinned contract's definition of the reason, or None for a
    reason the contract does not define.
    """
    by_reason: dict[str, dict[str, int]] = collections.defaultdict(dict)
    for score in scores:
        for reason, n in (score.get("skipped_by_reason") or {}).items():
            by_reason[reason][score["protocol"]] = int(n)
    rows = [
        {"reason": reason, "description": contract.get(reason), "total": sum(counts.values()), "by_protocol": counts}
        for reason, counts in by_reason.items()
    ]
    return sorted(rows, key=lambda r: (-r["total"], r["reason"]))


def _verdict(
    row: dict[str, Any] | None, outcome: StoryboardOutcome | None, *, measured: bool
) -> tuple[str, int | None, str | None]:
    """Graded steps take precedence over passing bundles."""
    if outcome is not None:
        if outcome.counts.failed:
            return storyboard_roadmap.STATUS_FAILING, outcome.counts.failed, "steps"
        if outcome.counts.passed:
            return storyboard_roadmap.STATUS_NO_FAILURES, 0, "steps"
        if outcome.bundle_status and all(v == _BUNDLE_PASSING for v in outcome.bundle_status.values()):
            return storyboard_roadmap.STATUS_NO_FAILURES, None, "bundle"
    elif row is not None and row["requires_controller"]:
        return storyboard_roadmap.STATUS_UNGRADABLE, None, None
    if not measured:
        return STATUS_NOT_MEASURED, None, None
    return STATUS_NOT_RUN, None, None


def _roadmap_fields(row: dict[str, Any] | None) -> dict[str, Any]:
    """What the roadmap adds to an item: its file, checks, ledger, BDD coverage, issues and notes.

    Null or empty for a storyboard the roadmap has no row for (``on_path`` false).
    """
    if row is None:
        return {
            "storyboard": None,
            "on_path": False,
            "requires_controller": None,
            "checks": None,
            "ledgered_failures": None,
            "gap": None,
            "divergence": None,
            "coverage": None,
            "scenarios": [],
            "tracking_issues": [],
            "tracking_coverage": None,
            "note": None,
        }
    return {
        "storyboard": row["storyboard"],
        "on_path": True,
        "requires_controller": row["requires_controller"],
        "checks": sum(row["checks"].values()),
        "ledgered_failures": len(row["ledgered_failures"]),
        "gap": storyboard_roadmap.gap(row),
        "divergence": row["divergence"],
        "coverage": row["coverage"],
        "scenarios": row["scenarios"],
        "tracking_issues": row["tracking_issues"],
        "tracking_coverage": row["tracking_coverage"],
        "note": " ".join((row["tracking_note"] or "").split()),
    }


def _item(
    storyboard_id: str,
    row: dict[str, Any] | None,
    outcome: StoryboardOutcome | None,
    *,
    measured: bool,
) -> dict[str, Any]:
    status, run_failed, measured_by = _verdict(row, outcome, measured=measured)
    roadmap = _roadmap_fields(row)
    ledgered = roadmap["ledgered_failures"]
    if ledgered is None or measured_by is None:
        disagrees: bool | None = None
    elif measured_by == "steps":
        disagrees = bool(ledgered) != bool(run_failed)
    else:
        disagrees = bool(ledgered)  # the runner's bundle says passing
    return {
        "storyboard": roadmap.pop("storyboard"),
        "storyboard_id": storyboard_id,
        "status": status,
        "measured_by": measured_by,
        "run_failed": run_failed,
        "skip_reasons": outcome.counts.skipped_by_reason if outcome else {},
        "message": outcome.message if outcome else None,
        "ledger_disagrees": disagrees,
        **roadmap,
    }


def build_items(rows: list[dict[str, Any]], outcomes: dict[str, StoryboardOutcome] | None) -> list[dict[str, Any]]:
    """One item per storyboard: every roadmap row, then off-path storyboards with steps."""
    by_id = {row["storyboard_id"]: row for row in rows}
    run = outcomes or {}
    # Bundle-only verdicts can fill roadmap rows, but cannot add rows without area evidence.
    off_path = sorted(key for key in run.keys() - by_id.keys() if run[key].counts != StepCounts())
    ids = [*by_id, *off_path]
    return [_item(i, by_id.get(i), run.get(i), measured=outcomes is not None) for i in ids]


def _totals(roadmap: dict[str, Any], items: list[dict[str, Any]], *, measured: bool) -> dict[str, Any]:
    """The roadmap's totals, with ``failing`` counted from this run (None when unmeasured).

    ``failing`` counts every item that failed, on the roadmap's path or not. The roadmap's own ``failing`` counts ledgered storyboards; it is kept as
    ``ledgered_failing``. ``ungradable`` counts the on-path storyboards that need
    ``comply_test_controller`` (``storyboard_spec.requires_controller``), whatever this run
    did with them.
    """
    failing = sum(1 for i in items if i["status"] == storyboard_roadmap.STATUS_FAILING) if measured else None
    totals = roadmap["totals"]
    ungradable = sum(1 for row in roadmap["rows"] if row["requires_controller"])
    return {**totals, "failing": failing, "ledgered_failing": totals.get("failing"), "ungradable": ungradable}


def build_next(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """This run's failures, then the storyboards it skipped as ``capability_unsupported``.

    Each entry is the item plus ``reason``: ``failing`` or ``capability_unsupported``.
    A storyboard the run graded with no failure is never listed.
    """
    failing = [i for i in items if i["status"] == storyboard_roadmap.STATUS_FAILING]
    unsupported = [
        i for i in items if i["status"] == STATUS_NOT_RUN and SKIP_CAPABILITY_UNSUPPORTED in i["skip_reasons"]
    ]
    return [
        *({**i, "reason": storyboard_roadmap.STATUS_FAILING} for i in failing),
        *({**i, "reason": SKIP_CAPABILITY_UNSUPPORTED} for i in unsupported),
    ]


def bdd_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every roadmap row no live BDD scenario grades, by gap kind in ``_GAP_ORDER``.

    The rows ``storyboard_roadmap.render()`` lists, ungradable storyboards included.
    """
    return [
        {
            "storyboard": row["storyboard"],
            "storyboard_id": row["storyboard_id"],
            "gap": kind,
            "checks": row["checks"],
            "requires_controller": row["requires_controller"],
            "tracking_issues": row["tracking_issues"],
        }
        for kind in _GAP_ORDER
        for row in rows
        if row["gap"] == kind
    ]


def read_liveness(bdd_artifacts: Path, repo: Path) -> dict[str, dict[str, Any]]:
    """The run's merged BDD liveness, folded the way scoreboard.json folds it.

    Imported here rather than at module level: the coverage scoreboard reads the BDD
    plugin's session format through ``tests/``, which the board needs only when it is
    handed BDD artifacts.
    """
    from scripts.audit import coverage_scoreboard

    return coverage_scoreboard.read_liveness(bdd_artifacts, repo)


def build(
    repo: Path,
    adcp: Path,
    *,
    liveness: dict[str, dict[str, Any]] | None = None,
    commit: str | None = None,
    run_id: str | None = None,
    repository: str | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """The whole board as one JSON-serializable dict."""
    score = storyboard_runner_score.build(repo, adcp, include_failures=True)
    roadmap = storyboard_roadmap.build(repo, adcp, liveness=liveness)
    contract = storyboard_spec.skip_reasons(storyboard_spec.dist_root(adcp, roadmap["pinned_version"]))
    protocols = [s["protocol"] for s in score["scores"]]
    steps, bundles = read_run(repo / "test-results" / score["run"] if score["run"] else None, protocols)
    for protocol_score in score["scores"]:
        protocol = protocol_score["protocol"]
        reported = protocol_score.pop("adcp_version")
        if reported is not None and reported != roadmap["pinned_version"]:
            raise storyboard_spec.StoryboardAuditError(
                f"{protocol} summary graded AdCP {reported}, expected {roadmap['pinned_version']}"
            )
        protocol_score["spec_version"] = roadmap["pinned_version"]
        protocol_score["pass_floor"] = storyboard_spec.pass_floor(repo, protocol)
        _include_summary_failures(steps, protocol, protocol_score.pop("failures"))
    outcomes = run_outcomes(steps, bundles)
    measured = outcomes is not None
    items = build_items(roadmap["rows"], outcomes)
    return {
        "schema_version": SCHEMA_VERSION,
        **run_identity.provenance(commit=commit, run_id=run_id, repository=repository, now=now),
        "adcp_version": roadmap["pinned_version"],
        "measured": measured,
        "run": score["run"],
        "protocols": protocols,
        "scores": score["scores"],
        "skip_reasons": build_skip_reasons(score["scores"], contract),
        "areas": build_areas(steps),
        "roadmap": {"totals": _totals(roadmap, items, measured=measured), "items": items},
        "ledger_disagreements": [i["storyboard"] for i in items if i["ledger_disagrees"]],
        "build_next": build_next(items),
        "bdd_gaps": bdd_gaps(items),
    }


def _area_cell(counts: dict[str, Any] | None) -> str:
    if not counts:
        return "—"
    return f"{counts['passed']} / {counts['failed']} / {counts['skipped']}"


def render_markdown(board: dict[str, Any]) -> str:
    """The runner score, the per-area table and the build-next list."""
    lines = [
        f"### Storyboard conformance — AdCP {board['adcp_version']}",
        "",
        run_identity.provenance_line(board),
        "",
        storyboard_runner_score.render({"run": board["run"], "scores": board["scores"], "runs_available": []}).rstrip(),
        "",
    ]
    if board["scores"]:
        lines += [
            "#### Grading baseline",
            "",
            "| Protocol | Passed | Pass floor | Runner SDK | AdCP |",
            "|---|---:|---:|---|---|",
        ]
        for score in board["scores"]:
            lines.append(
                f"| {score['protocol']} | {score['passed']} | {score['pass_floor']} | "
                f"{score['sdk_version'] or 'unknown'} | {score['spec_version']} |"
            )
        lines.append("")
    if board["skip_reasons"]:
        lines += ["#### Skips by reason", "", "| reason | " + " | ".join(board["protocols"]) + " |"]
        lines.append("|---|" + "---|" * len(board["protocols"]))
        for r in board["skip_reasons"]:
            lines.append(
                f"| `{r['reason']}` | " + " | ".join(str(r["by_protocol"].get(p, 0)) for p in board["protocols"]) + " |"
            )
        lines.append("")
    if board["areas"]:
        lines += [
            "#### Step dispositions by area (passed / failed / skipped)",
            "",
            "| area | " + " | ".join(board["protocols"]) + " |",
            "|---|" + "---|" * len(board["protocols"]),
        ]
        for area in board["areas"]:
            cells = " | ".join(_area_cell(area["protocols"].get(p)) for p in board["protocols"])
            lines.append(f"| {area['label']} | {cells} |")
        lines.append("")
    if board["ledger_disagreements"]:
        listed = ", ".join(f"`{s}`" for s in board["ledger_disagreements"])
        lines += [f"The ledger and this run disagree on whether these fail: {listed}.", ""]
    totals = board["roadmap"]["totals"]
    on_path = sum(1 for i in board["roadmap"]["items"] if i["on_path"])
    lines += [
        f"{totals['ungradable']} of {on_path} on-path storyboards need "
        "`comply_test_controller`, which salesagent does not support yet, so their status is unknown.",
        "",
        "#### Build next",
        "",
    ]
    if not board["measured"]:
        lines += ["This run left no runner record, so no storyboard is listed as failing.", ""]
    for item in board["build_next"]:
        issues = ", ".join(f"#{n}" for n in item["tracking_issues"]) or "no issue"
        message = f": {' '.join(item['message'].split())}" if item["message"] else ""
        lines.append(f"- `{item['storyboard'] or item['storyboard_id']}` ({item['reason']}) — {issues}{message}")
    if not board["build_next"]:
        lines.append(
            "Nothing: no storyboard failed in this run, and none was skipped for a capability salesagent "
            "does not declare."
        )
    lines += ["", "#### BDD gaps", "", "On-path storyboards no live BDD scenario grades, by gap kind.", ""]
    for kind in _GAP_ORDER:
        listed = [g for g in board["bdd_gaps"] if g["gap"] == kind]
        if listed:
            lines.append(f"- {kind} ({len(listed)}): " + ", ".join(f"`{g['storyboard']}`" for g in listed))
    if not board["bdd_gaps"]:
        lines.append("None: a live BDD scenario grades every on-path storyboard.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=_REPO_ROOT, help="repository checkout (test-results/, features)")
    parser.add_argument("--adcp", type=Path, default=None, help="pinned AdCP bundle (default: adcp_home())")
    parser.add_argument(
        "--bdd-artifacts",
        type=Path,
        default=None,
        help="the same run's BDD artifacts (liveness-sessions/), joined as the roadmap's liveness",
    )
    run_identity.add_publish_args(parser)
    args = parser.parse_args(argv)
    # The same catch as storyboard_spec.run_cli, which this CLI cannot use: it adds --out
    # and the provenance stamp to the one argument shape run_cli takes.
    try:
        adcp = args.adcp or storyboard_spec.adcp_home(args.repo)
        repo = args.repo.resolve()
        board = build(
            repo,
            adcp.resolve(),
            liveness=read_liveness(args.bdd_artifacts, repo) if args.bdd_artifacts else None,
            commit=args.commit,
            run_id=args.run_id,
            repository=args.repository,
        )
    except storyboard_spec.StoryboardAuditError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    run_identity.publish(args.out, "storyboard", board, render_markdown(board), echo=args.markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
