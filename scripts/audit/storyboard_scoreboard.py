#!/usr/bin/env python3
"""The storyboard conformance board, published beside the BDD coverage scoreboard.

One JSON document answering "what does salesagent need to build next" from sources that
already exist, combined rather than re-derived:

* what a CI run MEASURED: the AdCP storyboard runner's own per-protocol score
  (``storyboard_runner_score.build``), every step's disposition in the runner's full
  record (``storyboard_run_diff.dispositions``), and, with ``--bdd-artifacts``, the same
  run's BDD liveness (``coverage_scoreboard.read_liveness``);
* what the pinned spec grades and who tracks each gap: ``storyboard_roadmap.build``,
  which joins the pinned compliance tree, this repo's ``.feature`` files, the ledger and
  ``docs/test-obligations/storyboard-issue-map.yaml``;
* what each skip reason means: ``skip_result.reasons`` in the pinned runner-output
  contract (``storyboard_spec.skip_reasons``).

Report-only, like the Storyboard Conformance job it reads: nothing here gates a merge.

Output, under ``--out``:

``storyboard.json`` (``SCHEMA_VERSION`` 1)::

    schema_version  int
    generated_at, repository, commit, commit_url, run_id, run_url
                    the same stamp as scoreboard.json (run_identity.provenance)
    adcp_version    the pinned AdCP version the roadmap was graded against
    measured        false when the run left no runner record; scores/areas are then
                    empty and no storyboard is published as failing
    run             the test-results/<run> directory the scores came from, or null
    protocols       [str]
    scores          [{protocol, passed, failed, skipped, storyboards, skipped_by_reason}]
                    the runner's OWN counts, per protocol
    skip_reasons    [{reason, description, total, by_protocol: {protocol: n}}]
                    the runner's skipped_by_reason, summed across protocols, largest
                    first; description is the contract's, null for a reason it lacks
    areas           [{track, label, protocols: {protocol: {status, passed, failed,
                      skipped, not_selected, skipped_by_reason}},
                      storyboards: [{storyboard_id, protocols: {protocol: {...}}}]}]
                    step dispositions from the runner's record, grouped by the runner's
                    track and the storyboard each scenario belongs to
    roadmap         {totals, items: [{storyboard, storyboard_id, checks, status,
                      measured_by, run_failed, ledgered_failures, ledger_disagrees, gap,
                      divergence, coverage, scenarios, tracking_issues,
                      tracking_coverage, note}]}
                    status comes from THIS run: failing (a failed step), ungradable
                    (``storyboard_spec.requires_controller``: its ``requires:`` gate
                    names ``controller`` or a step calls comply_test_controller, so its
                    status is unknown until salesagent supports the tool), no_failures,
                    not_run (the run graded no step of it: absent, or only skipped) or
                    not_measured. measured_by is ``steps``
                    when the run graded steps of it, ``bundle`` when the record carries
                    none but the runner's one-storyboard bundle_results says
                    ``passing``, else null. run_failed is the run's failed steps, null
                    unless measured_by is ``steps``. ledgered_failures is the ledger's
                    count; ledger_disagrees is true when the ledger and the run differ
                    on whether the storyboard fails, null when measured_by is null.
                    totals are the roadmap's, except failing, which counts this run's
                    failing items (null when unmeasured), and two added counts: the
                    roadmap's ledger count as ledgered_failing, and ungradable, the
                    on-path storyboards that need comply_test_controller
    ledger_disagreements
                    [storyboard] every item whose ledger_disagrees is true
    build_next      the roadmap items to work on, in order: failing in this run, then
                    the gaps (storyboard_roadmap.gap) an issue already tracks, untracked
                    ones, claims no live scenario grades, and claims whose liveness was
                    not measured. Storyboards that need ``comply_test_controller`` are
                    left out: they are ungradable by design (see storyboard_roadmap),
                    not work to schedule.

Area counts are STEP dispositions, not the score: the runner's ``passed`` excludes
steps this walk sees (``storyboard_run_diff.runner_score`` says why), so the two are
published side by side and never summed into each other.

``storyboard.md`` — the runner score, the area table and the build-next list.

Usage::

    uv run python scripts/audit/storyboard_scoreboard.py --repo . --adcp "$ADCP_BUNDLE" \\
        --bdd-artifacts bdd-artifacts --out scoreboard --commit "$SHA" --run-id "$RUN_ID" \\
        --repository prebid/salesagent
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

from scripts.audit import (  # noqa: E402
    run_identity,
    storyboard_roadmap,
    storyboard_run_diff,
    storyboard_runner_score,
    storyboard_spec,
)

SCHEMA_VERSION = 1

#: Board-only states, beside the three ``storyboard_roadmap.status`` returns.
STATUS_NOT_MEASURED = "not_measured"
STATUS_NOT_RUN = "not_run"

#: build_next order: the gap kinds after this run's failures.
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


def _empty_counts() -> dict[str, Any]:
    return {"passed": 0, "failed": 0, "skipped": 0, "not_selected": 0, "skipped_by_reason": {}}


def _count(counts: dict[str, Any], step: storyboard_run_diff.StepRecord) -> None:
    """Add one step's disposition to *counts*. Every kind is matched; a new one raises."""
    match step.kind:
        case storyboard_run_diff.PASSED:
            counts["passed"] += 1
        case storyboard_run_diff.FAILED:
            counts["failed"] += 1
        case storyboard_run_diff.NOT_SELECTED:
            counts["not_selected"] += 1
        case storyboard_run_diff.SKIP | storyboard_run_diff.SKIP_MARKER:
            # A skip marker is the runner declining the whole storyboard: a skip, never a pass.
            counts["skipped"] += 1
            reason = step.reason or "unspecified"
            counts["skipped_by_reason"][reason] = counts["skipped_by_reason"].get(reason, 0) + 1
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
            _count(area["protocols"].setdefault(protocol, {"status": step.track_status, **_empty_counts()}), step)
            storyboard = area["storyboards"].setdefault(
                step.storyboard_id, {"storyboard_id": step.storyboard_id, "protocols": {}}
            )
            _count(storyboard["protocols"].setdefault(protocol, _empty_counts()), step)
    return [
        {**area, "storyboards": sorted(area["storyboards"].values(), key=lambda s: s["storyboard_id"])}
        for area in sorted(areas.values(), key=lambda a: a["track"])
    ]


def run_failures(steps: Steps) -> dict[str, int] | None:
    """storyboard_id -> failed steps in this run, across protocols; None when nothing was measured.

    Every storyboard the run GRADED a step of (passed or failed) is a key, so a 0 means
    "graded, nothing failed" and a missing key means "not graded". Skips, skip markers and
    unselected steps make no key: they stay in the area counts, but a storyboard made of
    nothing else has no failure count to publish.
    """
    if not steps:
        return None
    graded = (storyboard_run_diff.PASSED, storyboard_run_diff.FAILED)
    failed: dict[str, int] = {}
    for records in steps.values():
        for step in records:
            if step.kind in graded:
                failed[step.storyboard_id] = failed.get(step.storyboard_id, 0) + (
                    step.kind == storyboard_run_diff.FAILED
                )
    return failed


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


def _bundle_passing(storyboard_id: str, bundles: Bundles) -> bool:
    """Every protocol whose record has a one-storyboard bundle for it reports ``passing``."""
    verdicts = [b[storyboard_id] for b in bundles.values() if storyboard_id in b]
    return bool(verdicts) and all(v == _BUNDLE_PASSING for v in verdicts)


def _verdict(
    row: dict[str, Any], failures: dict[str, int] | None, bundles: Bundles
) -> tuple[str, int | None, str | None]:
    """This run's (status, run_failed, measured_by) for one storyboard.

    Status follows ``storyboard_roadmap.status``. ``run_failed`` is a count only when
    the run graded steps of the storyboard; ``measured_by`` says where the verdict came
    from: ``steps``, ``bundle`` (the runner's ``bundle_results`` said ``passing`` and
    the record carries no step of it), or None.
    """
    storyboard_id = row["storyboard_id"]
    if failures is not None and storyboard_id in failures:
        failed = failures[storyboard_id]
        status = storyboard_roadmap.status(row, failed=failed)
        if status != storyboard_roadmap.STATUS_UNGRADABLE:
            return status, failed, "steps"
    if row["requires_controller"]:
        return storyboard_roadmap.STATUS_UNGRADABLE, None, None
    if failures is None:
        return STATUS_NOT_MEASURED, None, None
    if _bundle_passing(storyboard_id, bundles):
        return storyboard_roadmap.STATUS_NO_FAILURES, None, "bundle"
    return STATUS_NOT_RUN, None, None


def _item(row: dict[str, Any], failures: dict[str, int] | None, bundles: Bundles) -> dict[str, Any]:
    status, run_failed, measured_by = _verdict(row, failures, bundles)
    ledgered = len(row["ledgered_failures"])
    if measured_by == "steps":
        disagrees: bool | None = bool(ledgered) != bool(run_failed)
    elif measured_by == "bundle":
        disagrees = bool(ledgered)  # the runner says passing
    else:
        disagrees = None
    return {
        "storyboard": row["storyboard"],
        "storyboard_id": row["storyboard_id"],
        "checks": sum(row["checks"].values()),
        "status": status,
        "measured_by": measured_by,
        "run_failed": run_failed,
        "ledgered_failures": ledgered,
        "ledger_disagrees": disagrees,
        "gap": storyboard_roadmap.gap(row),
        "divergence": row["divergence"],
        "coverage": row["coverage"],
        "scenarios": row["scenarios"],
        "tracking_issues": row["tracking_issues"],
        "tracking_coverage": row["tracking_coverage"],
        "note": " ".join((row["tracking_note"] or "").split()),
    }


def _totals(roadmap: dict[str, Any], items: list[dict[str, Any]], *, measured: bool) -> dict[str, Any]:
    """The roadmap's totals, with ``failing`` counted from this run (None when unmeasured).

    The roadmap's own ``failing`` counts ledgered storyboards; it is kept as
    ``ledgered_failing``. ``ungradable`` counts the on-path storyboards that need
    ``comply_test_controller`` (``storyboard_spec.requires_controller``), whatever this run
    did with them.
    """
    failing = sum(1 for i in items if i["status"] == storyboard_roadmap.STATUS_FAILING) if measured else None
    totals = roadmap["totals"]
    ungradable = sum(1 for row in roadmap["rows"] if row["requires_controller"])
    return {**totals, "failing": failing, "ledgered_failing": totals.get("failing"), "ungradable": ungradable}


def build_next(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """This run's failures first, then the gaps in ``_GAP_ORDER``; ungradable never."""
    gradable = [i for i in items if i["status"] != storyboard_roadmap.STATUS_UNGRADABLE]
    failing = [i for i in gradable if i["status"] == storyboard_roadmap.STATUS_FAILING]
    gaps = [i for kind in _GAP_ORDER for i in gradable if i["gap"] == kind and i not in failing]
    return [{**i, "reason": storyboard_roadmap.STATUS_FAILING if i in failing else i["gap"]} for i in [*failing, *gaps]]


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
    score = storyboard_runner_score.build(repo, adcp)
    roadmap = storyboard_roadmap.build(repo, adcp, liveness=liveness)
    contract = storyboard_spec.skip_reasons(storyboard_spec.dist_root(adcp, roadmap["pinned_version"]))
    protocols = [s["protocol"] for s in score["scores"]]
    steps, bundles = read_run(repo / "test-results" / score["run"] if score["run"] else None, protocols)
    failures = run_failures(steps)
    items = [_item(row, failures, bundles) for row in roadmap["rows"]]
    return {
        "schema_version": SCHEMA_VERSION,
        **run_identity.provenance(commit=commit, run_id=run_id, repository=repository, now=now),
        "adcp_version": roadmap["pinned_version"],
        "measured": failures is not None,
        "run": score["run"],
        "protocols": protocols,
        "scores": score["scores"],
        "skip_reasons": build_skip_reasons(score["scores"], contract),
        "areas": build_areas(steps),
        "roadmap": {"totals": _totals(roadmap, items, measured=failures is not None), "items": items},
        "ledger_disagreements": [i["storyboard"] for i in items if i["ledger_disagrees"]],
        "build_next": build_next(items),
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
    lines += [
        f"{totals['ungradable']} of {len(board['roadmap']['items'])} on-path storyboards need "
        "`comply_test_controller`, which salesagent does not support yet, so their status is unknown.",
        "",
        "#### Build next",
        "",
    ]
    if not board["measured"]:
        lines += ["This run left no runner record, so no storyboard is listed as failing.", ""]
    for item in board["build_next"]:
        issues = ", ".join(f"#{n}" for n in item["tracking_issues"]) or "no issue"
        lines.append(f"- `{item['storyboard']}` ({item['reason']}, {item['checks']} checks) — {issues}")
    if not board["build_next"]:
        lines.append(
            "Nothing: no on-path storyboard failed in this run, and a live BDD scenario grades every gradable one."
        )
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
