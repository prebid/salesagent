"""Check or refresh the storyboard pass counts and named steps from one in-network run.

Run from the repo root. CI uses the PR base commit so editing the checked-in
expectations cannot erase a regression. A new grading release starts its own
baseline because the set of eligible checks can change between releases.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.audit import storyboard_run_diff, storyboard_spec

_FLOOR = Path(".storyboard-pass-floor")
_STEPS = Path("tests/storyboard/passing_steps.json")


def _validate_steps(record: dict[str, Any]) -> None:
    """Baseline only stable, unambiguous IDs. The diff CLI also accepts legacy records with titles."""
    seen: set[tuple[str, str, str]] = set()
    for track in record["tracks"]:
        for scenario in track["scenarios"]:
            for step in scenario["steps"]:
                key = (track["track"], scenario["scenario"], step["step_id"])
                if not all(isinstance(part, str) and part and "::" not in part for part in key):
                    raise ValueError(f"Invalid step identity {key}")
                if key in seen or not isinstance(step["passed"], bool):
                    raise ValueError(f"Duplicate or invalid verdict for {key}")
                seen.add(key)


def _measure(directory: Path, protocol: str, version: str) -> tuple[int, list[str]]:
    summary = json.loads((directory / f"summary_{protocol}.json").read_text(encoding="utf-8"))
    path = directory / f"storyboard_run_{protocol}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    for report in (record, summary):
        if report["adcp_version"] != version or report["completeness"] != "complete":
            raise ValueError(f"{protocol}: expected a complete AdCP {version} run")
    if summary["agent_url"] != record["agent_url"]:
        raise ValueError(f"{protocol}: summary and record name different agents")
    for key in ("passed", "failed", "skipped"):
        if type(summary[key]) is not int or summary[key] < 0 or record["summary"][f"steps_{key}"] != summary[key]:
            raise ValueError(f"{protocol}: invalid or inconsistent {key} count")
    _validate_steps(record)
    steps = storyboard_run_diff.passing_steps(path)
    if not steps or not summary["passed"]:
        raise ValueError(f"{protocol}: no passing checks to baseline")
    return summary["passed"], steps


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], encoding="utf-8").strip()


def _regressed(base: str, version: str, counts: dict[str, int], steps: dict[str, list[str]]) -> bool:
    previous = _git("show", f"{base}:.storyboard-version")
    if previous != version:
        print(f"Grading release changed from {previous} to {version}. Review the new baseline for both protocols.")
        return False

    floors = json.loads(_git("show", f"{base}:{_FLOOR}"))
    # The first PR introducing named passes still has to respect the existing count floors.
    path = _STEPS.as_posix()
    named = json.loads(_git("show", f"{base}:{path}")) if _git("ls-tree", base, "--", path) else None
    failed = False
    for protocol, passed in counts.items():
        if passed < floors[protocol]:
            print(f"{protocol}: {passed} passes below the base floor of {floors[protocol]}", file=sys.stderr)
            failed = True
        if named is not None:
            for key in sorted(set(named[protocol]) - set(steps[protocol])):
                print(f"{protocol}: lost pass {key}", file=sys.stderr)
                failed = True
    return failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="the storyboard/ directory from one run")
    parser.add_argument("--base", default="HEAD", help="commit whose passing checks must be preserved")
    parser.add_argument("--write", action="store_true", help="write both files only after checking both protocols")
    args = parser.parse_args(argv)
    try:
        version = storyboard_spec.pinned_version(Path.cwd())
        counts: dict[str, int] = {}
        steps: dict[str, list[str]] = {}
        for protocol in ("mcp", "a2a"):
            counts[protocol], steps[protocol] = _measure(args.directory, protocol, version)
            print(f"{protocol}: {counts[protocol]} runner passes, {len(steps[protocol])} named passes")
        if _regressed(args.base, version, counts, steps):
            return 1
        files = {_FLOOR: counts, _STEPS: dict(sorted(steps.items()))}
        for path, measured in files.items():
            expected = json.dumps(measured, indent=2) + "\n"
            if args.write:
                path.write_text(expected, encoding="utf-8")
            elif path.read_text(encoding="utf-8") != expected:
                print(
                    f"{path} differs from this run. Re-run with --write and commit both baseline files.",
                    file=sys.stderr,
                )
                return 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.CalledProcessError,
        storyboard_spec.StoryboardAuditError,
    ) as exc:
        print(f"Cannot establish storyboard baseline: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
