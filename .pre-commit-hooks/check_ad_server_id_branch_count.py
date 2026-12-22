#!/usr/bin/env python3
"""
Quality-ci hook: ratchet the host code that still asks which ad server a record names.

The ast-grep rule ``no-ad-server-id-branch`` refuses an ad server id comparison outside
src/adapters/ and the factory. The sites that still branch are allowlisted where they stand by
an ``# ast-grep-ignore: no-ad-server-id-branch`` comment, each under a ``FIXME`` naming its
concern's issue (#2930 to #2934). ast-grep counts nothing, so an added comment would silence a
new branch with nothing failing. This counts the comments, and the templates' comparisons of
``'google_ad_manager'``, which the rule cannot read (ast-grep has no Jinja grammar).

- Fail only when a count increases
- Auto-lower the baseline when a count decreases
- Compares each baseline key against origin/main once the file exists there. Upstream source is
  not counted: the comments arrive with the rule, so main's count before it says nothing about
  the allowlist, and main's baseline file is the ceiling from the day it lands.

Uses shared ``count_ratchet`` for the skeleton and JSON codec, as
check_admin_raw_session_count.py does.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from count_ratchet import (
    iter_python_sources,
    json_baseline_io,
    parse_ratchet_args,
    resolve_ratchet_paths,
    run_count_ratchet,
)

BASELINE_FILE = ".ad-server-id-branch-baseline"
KEYS = ("src_ignores", "template_comparisons")

_IGNORE_COMMENT = re.compile(r"#\s*ast-grep-ignore:\s*no-ad-server-id-branch\b")
_TEMPLATE_COMPARISON = re.compile(r"""(?:==|!=)\s*['"]google_ad_manager['"]|['"]google_ad_manager['"]\s*(?:==|!=)""")


def count_id_branches(repo_root: Path) -> dict[str, int]:
    """Count the rule's allowlist comments under src/, and the templates' id comparisons."""
    return {
        "src_ignores": sum(
            len(_IGNORE_COMMENT.findall(text)) for _path, text in iter_python_sources(repo_root / "src")
        ),
        "template_comparisons": sum(
            len(_TEMPLATE_COMPARISON.findall(path.read_text(encoding="utf-8")))
            for path in sorted((repo_root / "templates").rglob("*.html"))
        ),
    }


def main() -> int:
    args = parse_ratchet_args("Check that the ad server id branches outside the adapters do not increase")
    repo_root, _src_path, baseline_file = resolve_ratchet_paths(baseline_name=BASELINE_FILE)
    read_baseline, write_baseline = json_baseline_io(KEYS)

    return run_count_ratchet(
        keys=KEYS,
        current=count_id_branches(repo_root),
        baseline_file=baseline_file,
        update_baseline=args.update_baseline,
        repo_root=repo_root,
        read_baseline=read_baseline,
        write_baseline=write_baseline,
        increase_header="Ad server id branch count increased!",
        increase_hints=(
            "Host code must not ask which ad server a record names (no-ad-server-id-branch).",
            "Put the behavior on the adapter and call it through the adapter the factory builds;",
            "do not allowlist a new site.",
            "",
            "To inspect:",
            "  uv run ast-grep scan --config sgconfig.yml --filter no-ad-server-id-branch",
            "  uv run python .pre-commit-hooks/check_ad_server_id_branch_count.py --update-baseline",
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
