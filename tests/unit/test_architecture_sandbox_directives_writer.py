"""Guard: only the controller registers a sandbox directive.

``src/core/sandbox_directives.py`` sits on get_products' path in every image, so the claim that
nothing but ``src/compliance_testing`` (absent from release images) writes to it is enforced by
``.ast-grep/rules/sandbox-directives-written-only-by-the-controller.yml``, run by
``make quality``. The cases below prove the rule fires on both writers from production code,
leaves the readers alone, and that its exemption still has a subject.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.unit._architecture_helpers import repo_root, stage_ast_grep_root, venv_ast_grep, write_ast_grep_probe

RULE_ID = "sandbox-directives-written-only-by-the-controller"
RULE_FILE = f".ast-grep/rules/{RULE_ID}.yml"

_WRITERS = """\
from src.core.sandbox_directives import SANDBOX_DIRECTIVES

SANDBOX_DIRECTIVES.force_get_products_arm(identity, arm)
SANDBOX_DIRECTIVES.force_upstream_unavailable(identity, "get_products", outage)
SANDBOX_DIRECTIVES.enter_format_scope(identity, "story")
SANDBOX_DIRECTIVES.seed_creative_format(identity, seeded)
"""

_READER = """\
from src.core.sandbox_directives import SANDBOX_DIRECTIVES

directive = SANDBOX_DIRECTIVES.take_get_products(req, identity)
formats = SANDBOX_DIRECTIVES.seeded_creative_formats(identity)
"""


def _scan(*paths: str, cwd: Path) -> list[dict]:
    proc = subprocess.run(
        [str(venv_ast_grep()), "scan", "--rule", RULE_FILE, *paths, "--json=compact"],
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )
    assert proc.returncode in (0, 1), f"ast-grep exited {proc.returncode}: {proc.stderr[:400]!r}"
    return json.loads(proc.stdout or "[]")


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    return stage_ast_grep_root(tmp_path)


@pytest.mark.parametrize("rel_dir", ["src/core/tools", "scripts/setup"])
def test_a_writer_outside_the_controller_is_refused(staged: Path, rel_dir: str) -> None:
    probe = write_ast_grep_probe(staged, rel_dir, _WRITERS)
    found = _scan(probe, cwd=staged)
    assert {m["ruleId"] for m in found} == {RULE_ID}
    assert len({m["range"]["start"]["line"] for m in found}) == 4, found


def test_the_reader_is_not_refused(staged: Path) -> None:
    probe = write_ast_grep_probe(staged, "src/core/tools", _READER)
    assert _scan(probe, cwd=staged) == []


def test_the_controller_exemption_is_live_not_prose() -> None:
    writer = "src/compliance_testing/scenarios/directives.py"
    text = (repo_root() / writer).read_text(encoding="utf-8")
    assert "SANDBOX_DIRECTIVES.force_get_products_arm(" in text
    assert _scan(writer, cwd=repo_root()) == []
