"""Guard: the sandbox-only controller package is reachable from ONE place, and images drop it by default.

``src/compliance_testing`` is the ``comply_test_controller`` tool, which the AdCP spec forbids
on production deployments "to anyone, on any surface" (comply-test-controller.mdx, Sandbox
gating). Two locks keep it off production, and each has a guard here:

- the runtime lock is only as good as the claim that nothing else imports the package: a
  second importer would wire it whatever the setting says, or fail to start in an image
  that does not contain it. The ENFORCEMENT is the ast-grep rule
  ``.ast-grep/rules/compliance-testing-imported-only-by-its-install-hook.yml``, run by
  ``make quality``; the cases below prove it fires on every spelling, fails the build, and
  that its one exemption still has a subject.
- the build-time lock is the Dockerfile's ``source`` stage, which removes the package unless
  ``INCLUDE_COMPLY_TEST_CONTROLLER=true``. The runtime stage must copy the PRUNED tree; a
  ``COPY . .`` there would ship the package in a layer even if a later step deleted it.
  The release workflow must not opt in.

The CI job ``comply-controller-image-strip`` builds the default image and checks the import
fails there; this file is the static half that runs on every commit.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit._architecture_helpers import repo_root, stage_ast_grep_root, venv_ast_grep, write_ast_grep_probe

_REPO = Path(__file__).resolve().parents[2]
RULE_ID = "compliance-testing-imported-only-by-its-install-hook"
RULE_FILE = f".ast-grep/rules/{RULE_ID}.yml"

#: Every spelling that loads the package, one per line, so each must be its own match.
_IMPORTERS = """\
import importlib

from src.compliance_testing import TOOL_NAME
import src.compliance_testing.controller
from src import compliance_testing

importlib.import_module("src.compliance_testing")
"""
_IMPORTER_LINES = 4

#: Naming the package in a sentence, or importing a sibling, is not an import.
_CLEAN = """\
from src.core import config

NOTE = "the controller lives in src/compliance_testing"
"""


def _scan(*paths: str, cwd: Path) -> list[dict]:
    proc = subprocess.run(
        [str(venv_ast_grep()), "scan", "--rule", RULE_FILE, *paths, "--json=compact"],
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )
    # 0 is clean and 1 is "violations found"; anything else means the rule did not run, and a
    # parse of its empty stdout would read as a clean scan.
    assert proc.returncode in (0, 1), f"ast-grep exited {proc.returncode}: {proc.stderr[:400]!r}"
    return json.loads(proc.stdout or "[]")


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    return stage_ast_grep_root(tmp_path)


@pytest.mark.parametrize("rel_dir", ["src/core/tools", "scripts/setup"])
def test_every_spelling_of_an_import_is_refused(staged: Path, rel_dir: str) -> None:
    probe = write_ast_grep_probe(staged, rel_dir, _IMPORTERS)
    found = _scan(probe, cwd=staged)
    assert {m["ruleId"] for m in found} == {RULE_ID}
    assert len({m["range"]["start"]["line"] for m in found}) == _IMPORTER_LINES, found


def test_a_mention_or_a_sibling_import_is_clean(staged: Path) -> None:
    probe = write_ast_grep_probe(staged, "src/core/tools", _CLEAN)
    assert _scan(probe, cwd=staged) == []


def test_the_install_hook_exemption_is_live_not_prose() -> None:
    registry = "src/core/tools/registry.py"
    assert '"src.compliance_testing"' in (repo_root() / registry).read_text(encoding="utf-8"), (
        f"{registry} no longer imports the package, so its `ignores:` entry in {RULE_FILE} has no subject"
    )
    assert _scan(registry, cwd=repo_root()) == []


def _stages(dockerfile: str) -> dict[str, str]:
    """Each build stage's text, keyed by its ``AS`` name (``runtime`` for the unnamed last one)."""
    parts = re.split(r"(?m)^FROM ", dockerfile)[1:]
    stages = {}
    for part in parts:
        header = part.splitlines()[0]
        match = re.search(r"\bAS\s+(\S+)", header, re.IGNORECASE)
        stages[match.group(1) if match else "runtime"] = part
    return stages


def test_default_image_build_drops_the_package() -> None:
    stages = _stages((_REPO / "Dockerfile").read_text(encoding="utf-8"))
    source = stages["source"]
    assert re.search(r"(?m)^ARG INCLUDE_COMPLY_TEST_CONTROLLER=false$", source)
    assert 'if [ "$INCLUDE_COMPLY_TEST_CONTROLLER" != "true" ]; then rm -rf /app/src/compliance_testing; fi' in source
    runtime = stages["runtime"]
    assert "COPY --chown=app:app --from=source /app /app" in runtime
    assert not re.search(r"(?m)^COPY (--chown=\S+ )?\. ", runtime), "runtime stage must copy the pruned tree only"


def test_release_workflow_does_not_opt_in() -> None:
    release = (_REPO / ".github" / "workflows" / "release-please.yml").read_text(encoding="utf-8")
    assert "INCLUDE_COMPLY_TEST_CONTROLLER" not in release
