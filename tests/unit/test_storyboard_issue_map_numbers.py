"""Structural guard: every issue number in the storyboard issue map is well-formed.

Offline by design (#2874): PR CI makes no GitHub call, so this cannot ask whether an
issue exists. It catches the typos that need no lookup: a quoted number, a ``#``
prefix that YAML reads as a comment, a negative or zero number, an extra digit, and
the same issue listed twice in one row. Whether a number names a real, open issue is
checked weekly by ``.github/workflows/storyboard-issue-map-cleanup.yml``.
"""

from __future__ import annotations

from typing import Any

import yaml

from scripts.audit import prune_closed_issues
from tests.unit._architecture_helpers import REPO_ROOT

#: Well above prebid/salesagent's issue numbers, well below a number with an extra
#: digit. Raise it when the repository's numbers approach it.
CEILING = 10_000


def number_problems(rows: dict[str, Any]) -> list[str]:
    """``storyboard: problem`` for every issue entry that is not a plausible issue number."""
    problems = []
    for storyboard, row in rows.items():
        issues = (row or {}).get("issues", [])
        if not isinstance(issues, list):
            problems.append(f"{storyboard}: issues is {issues!r}, not a list")
            continue
        for n in issues:
            if isinstance(n, bool) or not isinstance(n, int):
                problems.append(f"{storyboard}: {n!r} is not an integer")
            elif not 0 < n < CEILING:
                problems.append(f"{storyboard}: #{n} is outside 1..{CEILING - 1}")
        duplicates = sorted({n for n in issues if issues.count(n) > 1}, key=str)
        if duplicates:
            problems.append(f"{storyboard}: lists {duplicates} more than once")
    return problems


def test_every_mapped_issue_number_is_well_formed() -> None:
    text = (REPO_ROOT / prune_closed_issues.ISSUE_MAP).read_text(encoding="utf-8")
    rows = (yaml.safe_load(text) or {}).get("storyboards") or {}

    problems = number_problems(rows)

    assert problems == [], f"{prune_closed_issues.ISSUE_MAP} has malformed issue numbers:\n" + "\n".join(
        f"  {p}" for p in problems
    )


def test_the_guard_catches_each_typo_it_is_meant_to_catch() -> None:
    """Meta-test: a guard that cannot fail is not a guard."""
    rows = yaml.safe_load(
        """
        ok.yaml: {issues: [1512]}
        quoted.yaml: {issues: ["1512"]}
        extra_digit.yaml: {issues: [15120]}
        zero.yaml: {issues: [0]}
        twice.yaml: {issues: [1512, 1512]}
        scalar.yaml: {issues: 1512}
        boolean.yaml: {issues: [true]}
        untracked.yaml: {coverage: none}
        """
    )

    assert number_problems(rows) == [
        "quoted.yaml: '1512' is not an integer",
        "extra_digit.yaml: #15120 is outside 1..9999",
        "zero.yaml: #0 is outside 1..9999",
        "twice.yaml: lists [1512] more than once",
        "scalar.yaml: issues is 1512, not a list",
        "boolean.yaml: True is not an integer",
    ]
