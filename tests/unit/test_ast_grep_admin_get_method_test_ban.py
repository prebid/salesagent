"""Executable meta-test for the ast-grep ban on testing ``request.method`` against ``"GET"`` in the admin app.

The enforcement is the rule at ``.ast-grep/rules/admin-no-get-method-test.yml``, which runs
on the ``ast-grep scan`` line of ``make quality``. This module stands to it as
``tests/unit/test_ast_grep_test_flag_ban.py`` stands to the test-flag ban: it proves that
the rule fires on each spelling it names, that a match fails the build, and that the
spelling it steers toward is clean. It runs the real rule and re-implements nothing.

Why the rule exists: Flask answers ``HEAD`` from a ``GET`` rule, so a view that renders its
form under ``if request.method == "GET":`` runs its submit branch on ``HEAD``, a method the
CSRF check and the role check pass as a read (#2293).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.unit._architecture_helpers import stage_ast_grep_root, venv_ast_grep, write_ast_grep_probe

RULE_ID = "admin-no-get-method-test"
RULE_FILE = f".ast-grep/rules/{RULE_ID}.yml"

_VIEW = """\
from flask import request


def form_view():
    if {test}:
        return "the form"
    return "the submit"
"""


def _matches(root: Path, test: str, *, rel_dir: str = "src/admin/blueprints") -> tuple[int, list[dict]]:
    """Run the real rule over one probe view whose branch tests *test*: (exit code, matches)."""
    probe = write_ast_grep_probe(root, rel_dir, _VIEW.format(test=test))
    proc = subprocess.run(
        [str(venv_ast_grep()), "scan", "--rule", RULE_FILE, probe, "--json=compact"],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    )
    # 0 is a clean scan and 1 is a scan with matches. Any other code means the rule did not run.
    assert proc.returncode in (0, 1), f"ast-grep exited {proc.returncode}: {proc.stderr[:400]!r}"
    return proc.returncode, json.loads(proc.stdout or "[]")


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    """A disposable project root holding the real config and rules, so the rule's ``files:`` glob applies."""
    return stage_ast_grep_root(tmp_path)


@pytest.mark.parametrize(
    "test",
    [
        'request.method == "GET"',
        'request.method != "GET"',
        '"GET" == request.method',
        "request.method == 'GET'",
        'request.method in ("GET", "HEAD")',
        'request.method not in {"GET"}',
    ],
)
def test_a_test_of_the_method_against_get_fails_the_build(staged: Path, test: str) -> None:
    exit_code, found = _matches(staged, test)

    assert [match["ruleId"] for match in found] == [RULE_ID]
    assert exit_code == 1


@pytest.mark.parametrize(
    "test",
    ['request.method == "POST"', "request.method in SAFE_METHODS", 'request.args.get("method") == "GET"'],
)
def test_a_test_that_names_no_get_literal_is_clean(staged: Path, test: str) -> None:
    assert _matches(staged, test) == (0, [])


def test_the_rule_reads_the_admin_app_only(staged: Path) -> None:
    """The same line outside ``src/admin`` is another module's business."""
    assert _matches(staged, 'request.method == "GET"', rel_dir="src/core") == (0, [])
