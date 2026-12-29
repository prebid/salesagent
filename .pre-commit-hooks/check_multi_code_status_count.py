#!/usr/bin/env python3
"""
Quality-ci hook: ratchet the test assertions that accept several HTTP statuses.

The ast-grep rule ``test-status-assertion-names-one-code`` refuses, in tests/, an assert that
accepts more than one HTTP status (``in [200, 501]``, ``>= 400``, a named set). The files that
still hold such asserts are listed whole under the rule's ``ignores``, with no comment at each
site, so ``ast-grep scan`` alone would let a new site in one of them through. This runs the same
rule with ``ignores`` removed and counts every match:

- ``assertions``: the asserts that accept several statuses, in tests/;
- ``unmatched_ignores``: files under the rule's ``ignores`` with no match left. Its baseline is 0:
  a file whose sites are fixed leaves the list.

- Fail only when a count increases
- Auto-lower the baseline when a count decreases
- Compares each baseline key against origin/main once the file exists there, as
  check_ad_server_id_branch_count.py does: the rule arrives with the baseline, so main's count
  before it says nothing about the list.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path

import yaml
from count_ratchet import (
    json_baseline_io,
    parse_ratchet_args,
    resolve_ratchet_paths,
    run_count_ratchet,
    run_counting_tool,
)

BASELINE_FILE = ".multi-code-status-baseline"
KEYS = ("assertions", "unmatched_ignores")
RULE_FILE = ".ast-grep/rules/test-status-assertion-names-one-code.yml"

#: 0 = no match, 1 = error-level matches. Anything else is a usage or rule error.
COMPLETE_RETURNCODES = frozenset({0, 1})


def _ast_grep_emitted_a_whole_report(stdout: str) -> str | None:
    """``--json=compact`` writes one complete array, ``[]`` when clean: a run that died leaves none."""
    try:
        matches = json.loads(stdout.strip() or "")
    except json.JSONDecodeError:
        return None
    return f"{len(matches)} matches in a complete JSON report" if isinstance(matches, list) else None


def count_multi_code_assertions(repo_root: Path) -> dict[str, int]:
    """Run the rule over tests/ with its ``ignores`` removed, and count its matches."""
    rule = yaml.safe_load((repo_root / RULE_FILE).read_text(encoding="utf-8"))
    ignores = rule.pop("ignores")
    result = run_counting_tool(
        [
            str(Path(sys.executable).with_name("ast-grep")),
            "scan",
            "--inline-rules",
            yaml.safe_dump(rule),
            "--json=compact",
            "tests/",
        ],
        cwd=repo_root,
        label="ast-grep",
        accepts_returncode=COMPLETE_RETURNCODES.__contains__,
        completion_marker=_ast_grep_emitted_a_whole_report,
    )
    matches = json.loads(result.stdout)
    matched_files = [match["file"] for match in matches]
    return {
        "assertions": len(matches),
        "unmatched_ignores": sum(1 for glob in ignores if not fnmatch.filter(matched_files, glob)),
    }


def main() -> int:
    args = parse_ratchet_args("Check that the test assertions accepting several HTTP statuses do not increase")
    repo_root, _src_path, baseline_file = resolve_ratchet_paths(baseline_name=BASELINE_FILE)
    read_baseline, write_baseline = json_baseline_io(KEYS)

    return run_count_ratchet(
        keys=KEYS,
        current=count_multi_code_assertions(repo_root),
        baseline_file=baseline_file,
        update_baseline=args.update_baseline,
        repo_root=repo_root,
        read_baseline=read_baseline,
        write_baseline=write_baseline,
        increase_header="Test assertions accepting several HTTP statuses increased!",
        increase_hints=(
            "A test asserts the one status its request gets, with == (test-status-assertion-names-one-code).",
            "A route that answers two statuses for two inputs gets one test per input.",
            "A file whose sites are all fixed leaves the rule's ignores.",
            "",
            "To inspect:",
            "  uv run ast-grep scan --config sgconfig.yml --filter test-status-assertion-names-one-code",
            f"  (and, for the listed files, the rule in {RULE_FILE} without its ignores)",
            "  uv run python .pre-commit-hooks/check_multi_code_status_count.py --update-baseline",
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
