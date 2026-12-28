#!/usr/bin/env python3
"""The storyboard runner's own score per protocol, which no pytest summary can show.

A storyboard check that PASSES produces no pytest item. The conformance suite's
item list is therefore its FAILURES, and reading the job as green says only that
the ledger covered every failure — it says nothing about how many checks passed.
That number lives in the runner's own ``summary_<protocol>.json``, and until this
script it was legible only by opening a local artifact, which is why the figure
this job exists to hold travelled by memory: 30 passed per protocol over 72
storyboards, reproduced across six in-network runs.

It also lists every CONFORMANCE GAP the run graded: each failing check, with the
runner's reason and the issues ``docs/test-obligations/storyboard-issue-map.yaml``
records for its storyboard. The conformance suite reports these without failing the
job (``tests/storyboard/test_storyboard_conformance.py::test_storyboard_check``), so
this table is where they are read; ``--jsonl`` emits one row per gap, the same rows,
for any other report to consume. Beside each protocol's score it prints the
``.storyboard-pass-floor`` the suite holds it to.

Reporting only: the floor is asserted by the suite, not here. Read-only. Emits JSON,
``--jsonl`` or ``--markdown``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

from scripts.audit import ledger, run_identity, storyboard_spec  # noqa: E402

#: Where ``run_all_tests.sh storyboard`` leaves the runner's per-protocol summary.
RESULTS_GLOB = "test-results/*/storyboard/summary_*.json"
#: The per-protocol pass floor the conformance suite enforces.
PASS_FLOOR = Path(".storyboard-pass-floor")
_STORYBOARD_ID_RE = re.compile(r"^id:\s*(\S+)\s*$", re.M)
#: How much of the runner's reason a table cell carries.
_REASON_WIDTH = 160


def _storyboard_paths(repo: Path, adcp: Path) -> dict[str, list[str]]:
    """Runner ``storyboard_id`` -> its pinned-tree paths, which is what the issue map is keyed by.

    One id can live at more than one path (a ``domains/`` and a ``protocols/`` copy); the
    issue map keys the on-path one, so every path is kept and the lookup takes the first
    the map has.

    Empty when the pinned bundle is not present: the gaps are still listed, without issues.
    """
    try:
        dist = storyboard_spec.dist_root(adcp, storyboard_spec.pinned_version(repo))
    except Exception:  # noqa: BLE001 - an unresolvable pin leaves the issue column blank, never the table
        return {}
    if not dist.is_dir():
        return {}
    paths: dict[str, list[str]] = {}
    for storyboard in storyboard_spec.storyboards(dist):
        match = _STORYBOARD_ID_RE.search(storyboard.text)
        if match:
            paths.setdefault(match.group(1), []).append(storyboard.rel)
    return paths


def _gaps(path: Path, paths: dict[str, list[str]], issue_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per check this protocol's run graded as failing."""
    protocol = path.name[len("summary_") : -len(".json")]
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for failure in data.get("failures") or []:
        rels = paths.get(str(failure.get("storyboard_id")), [])
        tracking = next((issue_map[rel] for rel in rels if rel in issue_map), {})
        rows.append(
            {
                "protocol": protocol,
                "storyboard_id": failure.get("storyboard_id"),
                "step_id": failure.get("step_id"),
                "reason": " ".join(str(failure.get("reason", "")).split())[:_REASON_WIDTH],
                "issues": list(tracking.get("issues") or []),
            }
        )
    return rows


def _floor(repo: Path) -> dict[str, int]:
    path = repo / PASS_FLOOR
    return {k: int(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()} if path.is_file() else {}


def _score(path: Path) -> dict[str, Any]:
    """One protocol's score. ``storyboards`` counts what the runner actually executed."""
    data = json.loads(path.read_text(encoding="utf-8"))
    executed = data.get("storyboardsExecuted") or data.get("storyboards_executed") or []
    return {
        "protocol": path.name[len("summary_") : -len(".json")],
        "run": path.parent.parent.name,
        "passed": data.get("passed"),
        "failed": data.get("failed"),
        "skipped": data.get("skipped"),
        "storyboards": len(executed),
    }


def build(repo: Path, adcp: Path) -> dict[str, Any]:
    """Every per-protocol score under the newest run directory that has one.

    ``adcp`` is unused: the subject is what a run MEASURED, not what the pin
    declares. It stays in the signature because ``run_cli`` supplies the one
    argument shape every audit script here takes.

    Scores come from ONE run directory — the newest that contains any summary, as
    ``run_identity.newest_run`` orders runs. Pooling protocols across runs would put
    an mcp figure from one execution beside an a2a figure from another and print
    them as a pair.
    """
    summaries = sorted(repo.glob(RESULTS_GLOB))
    newest = run_identity.newest_run(repo / "test-results", "storyboard/summary_*.json")
    chosen = [p for p in summaries if newest is not None and p.parent.parent == newest]
    paths = _storyboard_paths(repo, adcp) if chosen else {}
    issue_map = ledger.load_issue_map(repo) if chosen else {}
    gaps = [row for p in chosen for row in _gaps(p, paths, issue_map)]
    return {
        "run": newest.name if newest else None,
        "scores": sorted((_score(p) for p in chosen), key=lambda s: s["protocol"]),
        "runs_available": sorted({p.parent.parent.name for p in summaries}),
        "floor": _floor(repo),
        "gaps": sorted(gaps, key=lambda g: (str(g["storyboard_id"]), str(g["step_id"]), g["protocol"])),
    }


def render(result: dict[str, Any]) -> str:
    """A markdown table, or an explicit statement that nothing was measured.

    The empty case is NOT an empty table. An instrument that prints a shape when
    it read no input is the failure mode
    ``tests/unit/test_architecture_audit_scripts_have_a_subject.py`` was written
    about: a reader takes the shape for a measurement. So the absent case says
    what is absent and where it was looked for.
    """
    lines = ["### Storyboard runner score", ""]
    if not result["scores"]:
        lines += [
            f"**NOT MEASURED** — no `{RESULTS_GLOB}` under the repository root.",
            "",
            "The runner reported no per-protocol summary, so this run's pass count is",
            "unknown rather than zero. If the conformance step above failed before the",
            "runner executed, that failure is the finding and this is its consequence.",
        ]
        return "\n".join(lines) + "\n"

    lines += [
        f"From `{result['run']}`. A passing check produces no pytest item, so these",
        "counts are the runner's own and cannot be read off the suite's summary.",
        "",
        "| protocol | passed | pass floor | failed | skipped | storyboards |",
        "|---|---|---|---|---|---|",
    ]
    floor = result.get("floor") or {}
    for s in result["scores"]:
        lines.append(
            f"| {s['protocol']} | {s['passed']} | {floor.get(s['protocol'], '-')} | {s['failed']} | "
            f"{s['skipped']} | {s['storyboards']} |"
        )
    gaps = result.get("gaps") or []
    lines += [
        "",
        f"### Conformance gaps ({len(gaps)} failing checks)",
        "",
        "Each is a check the runner graded as failing. The job reports these and does not fail on",
        "them; it fails when a protocol passes fewer checks than its pass floor.",
        "",
    ]
    if gaps:
        lines += ["| storyboard | protocol | failing step | cause | issues |", "|---|---|---|---|---|"]
        for g in gaps:
            issues = ", ".join(f"#{n}" for n in g["issues"]) or "untracked"
            reason = g["reason"].replace("|", "\\|")
            lines.append(f"| `{g['storyboard_id']}` | {g['protocol']} | `{g['step_id']}` | {reason} | {issues} |")
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def jsonl(result: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per conformance gap: the table above, for another report to consume."""
    return list(result.get("gaps") or [])


def main() -> int:
    return storyboard_spec.run_cli(__doc__ or "", build, render, jsonl)


if __name__ == "__main__":
    raise SystemExit(main())
