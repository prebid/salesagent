#!/usr/bin/env python3
"""
Quality-ci hook: ratchet the blanket ``except`` handlers in src/adapters/ that answer in GAM's place.

A handler of ``except Exception`` / ``except BaseException`` / a bare ``except:`` (or a tuple
holding either name) that does not re-raise and returns or assigns a value turns any fault,
an auth failure or a programming error alike, into a substitute answer: ``False``, ``[]``,
``None``, zero metrics, Eastern time. The caller cannot tell the substitute from a real
answer, and nothing fails. ``GAMReportingService.network_timezone`` was one (#2946).

Each existing handler is debt, tracked as an issue rather than allowlisted where it stands, so
there are no per-site ignore comments: the count may only shrink, and a new handler of this
shape fails at once. Catch the type you expect, let the fault reach the caller's error
handling, or classify it with ``map_gam_exception``.

- Fail only when the count increases
- Auto-lower the baseline when it decreases
- Compares the baseline against origin/main once the file exists there; before that, against
  upstream source counted the same way

Uses shared ``count_ratchet`` for the skeleton and int baseline codec, as
check_type_ignore_count.py does.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from count_ratchet import (
    int_baseline_io,
    iter_python_sources,
    parse_ratchet_args,
    resolve_ratchet_paths,
    run_count_ratchet,
)

BASELINE_FILE = ".adapter-blanket-except-baseline"
ADAPTERS_DIR = "src/adapters"
KEY = "substitute_value_handlers"
KEYS = (KEY,)
_BLANKET = frozenset({"Exception", "BaseException"})


def _is_blanket(kind: ast.expr | None) -> bool:
    """A bare ``except:``, or a handler type naming Exception or BaseException."""
    if kind is None:
        return True
    if isinstance(kind, ast.Name):
        return kind.id in _BLANKET
    if isinstance(kind, ast.Attribute):
        return kind.attr in _BLANKET
    if isinstance(kind, ast.Tuple):
        return any(_is_blanket(element) for element in kind.elts)
    return False


def _substitutes_a_value(handler: ast.ExceptHandler) -> bool:
    """The handler never re-raises, and returns or assigns something in the fault's place."""
    nodes = [node for statement in handler.body for node in ast.walk(statement)]
    if any(isinstance(node, ast.Raise) for node in nodes):
        return False
    return any(isinstance(node, (ast.Return, ast.Assign, ast.AugAssign, ast.AnnAssign)) for node in nodes)


def count_substitute_value_handlers(adapters_path: Path) -> int:
    """Count the blanket handlers under *adapters_path* that substitute a value for the fault."""
    return sum(
        1
        for _path, text in iter_python_sources(adapters_path)
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.ExceptHandler) and _is_blanket(node.type) and _substitutes_a_value(node)
    )


def main() -> int:
    args = parse_ratchet_args("Check that src/adapters gains no blanket except that substitutes a value")
    repo_root, _src_path, baseline_file = resolve_ratchet_paths(baseline_name=BASELINE_FILE)
    read_baseline, write_baseline = int_baseline_io(KEY)

    return run_count_ratchet(
        keys=KEYS,
        current={KEY: count_substitute_value_handlers(repo_root / ADAPTERS_DIR)},
        baseline_file=baseline_file,
        update_baseline=args.update_baseline,
        repo_root=repo_root,
        parse_upstream=lambda text: {KEY: int(text.strip())},
        count_upstream=lambda tree: {KEY: count_substitute_value_handlers(tree / ADAPTERS_DIR)},
        read_baseline=read_baseline,
        write_baseline=write_baseline,
        increase_header="Blanket except handlers that substitute a value in src/adapters increased!",
        increase_hints=(
            "A blanket except that returns or assigns a value answers in the ad server's place:",
            "the caller cannot tell the substitute from a real answer. Catch the type you expect,",
            "let the fault reach the caller, or classify it with map_gam_exception and raise it.",
            "",
            "To inspect: uv run python .pre-commit-hooks/check_adapter_blanket_except_count.py",
        ),
        format_key=lambda _key: "substitute-value blanket except",
    )


if __name__ == "__main__":
    sys.exit(main())
