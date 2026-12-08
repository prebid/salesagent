#!/usr/bin/env python3
"""The storyboard conformance board, published beside the BDD coverage scoreboard.

One JSON document answering "what does salesagent need to build next" from two sources
that already exist, combined rather than re-derived:

* what a CI run MEASURED: the AdCP storyboard runner's own per-protocol score
  (``storyboard_runner_score.build``) and, per area, the disposition of every step in
  the runner's full record (``storyboard_run_diff.dispositions``);
* what the pinned spec grades and who tracks each gap: ``storyboard_roadmap.build``,
  which joins the pinned compliance tree, this repo's ``.feature`` files, the ledger and
  ``docs/test-obligations/storyboard-issue-map.yaml``.

Report-only, like the Storyboard Conformance job it reads: nothing here gates a merge.

Output, under ``--out``:

``storyboard.json`` (``SCHEMA_VERSION`` 1)::

    schema_version  int
    generated_at, repository, commit, commit_url, run_id, run_url
                    the same stamp as scoreboard.json (coverage_scoreboard.provenance)
    adcp_version    the pinned AdCP version the roadmap was graded against
    measured        false when the run left no runner summary; scores/areas are then empty
    run             the test-results/<run> directory the scores came from, or null
    protocols       [str]
    scores          [{protocol, passed, failed, skipped, storyboards, skipped_by_reason}]
                    the runner's OWN counts, per protocol
    skip_reasons    [{reason, description, total, by_protocol: {protocol: n}}]
                    the runner's skipped_by_reason, summed across protocols, largest first
    areas           [{track, label, protocols: {protocol: {status, passed, failed,
                      skipped, not_selected, skipped_by_reason}},
                      storyboards: [{storyboard_id, protocols: {protocol: {...}}}]}]
                    step dispositions from the runner's record, grouped by the runner's
                    track and the storyboard each scenario belongs to
    roadmap         {totals, items: [{storyboard, storyboard_id, checks, status, gap,
                      divergence, coverage, scenarios, tracking_issues,
                      tracking_coverage, note}]}
    build_next      the roadmap items to work on, in order: measured failures, then
                    gaps an issue already tracks, then untracked gaps. Storyboards that
                    need ``comply_test_controller`` are left out: they are ungradable by
                    design (see storyboard_roadmap), not work to schedule.

Area counts are STEP dispositions, not the score: the runner's ``passed`` excludes
steps this walk sees (``storyboard_run_diff.runner_score`` says why), so the two are
published side by side and never summed into each other.

``storyboard.md`` — the runner score, the area table and the build-next list.

Usage::

    uv run python scripts/audit/storyboard_scoreboard.py --repo . --adcp "$ADCP_BUNDLE" \\
        --out scoreboard --commit "$SHA" --run-id "$RUN_ID" --repository prebid/salesagent
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

from scripts.audit import (  # noqa: E402
    coverage_scoreboard,
    storyboard_roadmap,
    storyboard_run_diff,
    storyboard_runner_score,
    storyboard_spec,
)

SCHEMA_VERSION = 1

#: What each runner skip reason means for this agent, for a reader who has not read the
#: runner-output contract. Reasons not listed here are published with no description.
SKIP_REASONS: dict[str, str] = {
    "not_applicable": "The storyboard does not apply to what the agent declares",
    "missing_tool": "The agent does not expose a tool the storyboard calls",
    "missing_test_controller": "Needs comply_test_controller, which salesagent does not expose by design",
    "requirement_unmet": "A storyboard-level requirement is not available on this run",
    "prerequisite_failed": "An earlier step this one depends on did not pass",
    "capability_profile_mismatch": "Outside the capability profile the agent declares",
    "fixture_unavailable": "The runner's test kit cannot build an input for the declared contract",
    "fixture_unsatisfied": "No qualifying fixture could be found or created",
    "unsatisfied_contract": "A runner contract the storyboard declares is unavailable",
    "peer_branch_taken": "Another branch of the same phase was graded instead",
    "peer_substituted": "A peer step supplied the state this step would have set up",
    "no_phases": "The storyboard has no phases to run",
}

#: ``storyboard_run_diff.dispositions`` value for a whole storyboard the runner declined.
_SKIP_MARKER_REASON = "requirement_unmet"


#: build_next order: the gap kinds after measured failures.
_GAP_ORDER = (storyboard_roadmap.GAP_TRACKED, storyboard_roadmap.GAP_UNTRACKED)


def _key(storyboard_id: str) -> str:
    """The runner's spelling and the roadmap's, joined the way the ledger joins them."""
    return storyboard_id.replace("-", "_")


def _empty_counts() -> dict[str, Any]:
    return {"passed": 0, "failed": 0, "skipped": 0, "not_selected": 0, "skipped_by_reason": {}}


def _count(counts: dict[str, Any], disposition: str) -> None:
    """Add one step's disposition (``storyboard_run_diff`` vocabulary) to *counts*."""
    kind, _, reason = disposition.partition(":")
    if kind == "skip_marker":
        kind, reason = "skip", _SKIP_MARKER_REASON
    if kind == "skip":
        counts["skipped"] += 1
        by_reason = counts["skipped_by_reason"]
        by_reason[reason] = by_reason.get(reason, 0) + 1
    elif kind == "not_selected":
        counts["not_selected"] += 1
    elif kind in ("passed", "failed"):
        counts[kind] += 1


def _tracks(record: Path) -> dict[str, dict[str, str]]:
    """track -> the runner's own label and verdict for it."""
    data = json.loads(record.read_text(encoding="utf-8"))
    return {
        str(t.get("track")): {"label": t.get("label") or str(t.get("track")), "status": t.get("status")}
        for t in data.get("tracks") or []
    }


def build_areas(run: Path | None, protocols: list[str]) -> list[dict[str, Any]]:
    """Per runner track, per storyboard: step dispositions for each protocol."""
    areas: dict[str, dict[str, Any]] = {}
    for protocol in protocols:
        record = storyboard_run_diff.record_for(run, protocol) if run is not None else None
        if record is None:
            continue
        tracks = _tracks(record)
        for track, meta in tracks.items():
            area = areas.setdefault(track, {"track": track, "label": meta["label"], "protocols": {}, "storyboards": {}})
            area["protocols"].setdefault(protocol, {"status": meta["status"], **_empty_counts()})
        for step, disposition in storyboard_run_diff.dispositions(record).items():
            track, _, rest = step.partition("::")
            # A runner scenario is ``<declared storyboard id>/<phase>``, and a declared id
            # can itself be namespaced (``media_buy_seller/invalid_transitions``), so the
            # storyboard is everything before the LAST slash.
            scenario = rest.split("::", 1)[0]
            storyboard_id = scenario.rsplit("/", 1)[0]
            area = areas.setdefault(track, {"track": track, "label": track, "protocols": {}, "storyboards": {}})
            _count(area["protocols"].setdefault(protocol, {"status": None, **_empty_counts()}), disposition)
            storyboard = area["storyboards"].setdefault(
                storyboard_id, {"storyboard_id": storyboard_id, "protocols": {}}
            )
            _count(storyboard["protocols"].setdefault(protocol, _empty_counts()), disposition)
    return [
        {**area, "storyboards": sorted(area["storyboards"].values(), key=lambda s: s["storyboard_id"])}
        for area in sorted(areas.values(), key=lambda a: a["track"])
    ]


def build_skip_reasons(scores: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The runner's ``skipped_by_reason``, one row per reason, largest total first."""
    by_reason: dict[str, dict[str, int]] = collections.defaultdict(dict)
    for score in scores:
        for reason, n in (score.get("skipped_by_reason") or {}).items():
            by_reason[reason][score["protocol"]] = int(n)
    rows = [
        {
            "reason": reason,
            "description": SKIP_REASONS.get(reason),
            "total": sum(counts.values()),
            "by_protocol": counts,
        }
        for reason, counts in by_reason.items()
    ]
    return sorted(rows, key=lambda r: (-r["total"], r["reason"]))


def _item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "storyboard": row["storyboard"],
        "storyboard_id": row["storyboard_id"],
        "checks": sum(row["checks"].values()),
        "status": storyboard_roadmap.status(row),
        "ledgered_failures": len(row["ledgered_failures"]),
        "gap": storyboard_roadmap.gap(row),
        "divergence": row["divergence"],
        "coverage": row["coverage"],
        "scenarios": row["scenarios"],
        "tracking_issues": row["tracking_issues"],
        "tracking_coverage": row["tracking_coverage"],
        "note": " ".join((row["tracking_note"] or "").split()),
    }


def build_next(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Measured failures first, then tracked gaps, then untracked ones; ungradable never."""
    gradable = [i for i in items if i["status"] != storyboard_roadmap.STATUS_UNGRADABLE]
    failing = [i for i in gradable if i["status"] == storyboard_roadmap.STATUS_FAILING]
    gaps = [i for kind in _GAP_ORDER for i in gradable if i["gap"] == kind and i not in failing]
    return [{**i, "reason": storyboard_roadmap.STATUS_FAILING if i in failing else i["gap"]} for i in [*failing, *gaps]]


def build(
    repo: Path,
    adcp: Path,
    *,
    commit: str | None = None,
    run_id: str | None = None,
    repository: str | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """The whole board as one JSON-serializable dict."""
    score = storyboard_runner_score.build(repo, adcp)
    roadmap = storyboard_roadmap.build(repo, adcp)
    protocols = [s["protocol"] for s in score["scores"]]
    run = repo / "test-results" / score["run"] if score["run"] else None
    items = [_item(row) for row in roadmap["rows"]]
    return {
        "schema_version": SCHEMA_VERSION,
        **coverage_scoreboard.provenance(commit=commit, run_id=run_id, repository=repository, now=now),
        "adcp_version": roadmap["pinned_version"],
        "measured": bool(score["scores"]),
        "run": score["run"],
        "protocols": protocols,
        "scores": score["scores"],
        "skip_reasons": build_skip_reasons(score["scores"]),
        "areas": build_areas(run, protocols),
        "roadmap": {"totals": roadmap["totals"], "items": items},
        "build_next": build_next(items),
    }


def _area_cell(counts: dict[str, Any] | None) -> str:
    if not counts:
        return "—"
    return f"{counts['passed']} / {counts['failed']} / {counts['skipped']}"


def render_markdown(board: dict[str, Any]) -> str:
    """The runner score, the per-area table and the build-next list."""
    source = board["run_url"] or board["run_id"] or "local artifacts"
    lines = [
        f"### Storyboard conformance — AdCP {board['adcp_version']}",
        "",
        f"Commit `{board['commit'] or 'unknown'}`, run {source}, generated {board['generated_at']}.",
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
    lines += ["#### Build next", ""]
    for item in board["build_next"]:
        issues = ", ".join(f"#{n}" for n in item["tracking_issues"]) or "no issue"
        lines.append(f"- `{item['storyboard']}` ({item['reason']}, {item['checks']} checks) — {issues}")
    if not board["build_next"]:
        lines.append("Nothing: every graded storyboard is claimed by a scenario and none is failing.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=_REPO_ROOT, help="repository checkout (test-results/, features)")
    parser.add_argument("--adcp", type=Path, default=None, help="pinned AdCP bundle (default: adcp_home())")
    parser.add_argument("--out", type=Path, default=Path("test-results") / "coverage-scoreboard")
    parser.add_argument("--commit", help="commit sha the run was produced from")
    parser.add_argument("--run-id", help="CI run id the run came from")
    parser.add_argument("--repository", help="owner/name, for links")
    parser.add_argument("--markdown", action="store_true", help="also print the markdown to stdout")
    args = parser.parse_args(argv)
    # The same catch as storyboard_spec.run_cli, which this CLI cannot use: it adds --out
    # and the provenance stamp to the one argument shape run_cli takes.
    try:
        adcp = args.adcp or storyboard_spec.adcp_home(args.repo)
        board = build(
            args.repo.resolve(), adcp.resolve(), commit=args.commit, run_id=args.run_id, repository=args.repository
        )
    except storyboard_spec.StoryboardAuditError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "storyboard.json").write_text(json.dumps(board, separators=(",", ":")) + "\n", encoding="utf-8")
    markdown = render_markdown(board)
    (args.out / "storyboard.md").write_text(markdown, encoding="utf-8")
    if args.markdown:
        sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
