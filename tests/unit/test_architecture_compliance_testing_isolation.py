"""Guard: the sandbox-only controller package is reachable from ONE place, and images drop it by default.

``src/compliance_testing`` is the ``comply_test_controller`` tool, which the AdCP spec forbids
on production deployments "to anyone, on any surface" (comply-test-controller.mdx, Sandbox
gating). Two locks keep it off production, and each has a guard here:

- the runtime lock is only as good as the claim that nothing else imports the package: a
  second importer would wire it whatever the setting says, or fail to start in an image
  that does not contain it. So the registry's install hook is the one importer.
- the build-time lock is the Dockerfile's ``source`` stage, which removes the package unless
  ``INCLUDE_COMPLY_TEST_CONTROLLER=true``. The runtime stage must copy the PRUNED tree; a
  ``COPY . .`` there would ship the package in a layer even if a later step deleted it.
  The release workflow must not opt in.

The CI job ``comply-controller-image-strip`` builds the default image and checks the import
fails there; this file is the static half that runs on every commit.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_PACKAGE = "src.compliance_testing"
_PACKAGE_DIR = _REPO / "src" / "compliance_testing"
#: The install hook (``_install_compliance_testing``) is the one importer outside the package.
_ALLOWED_IMPORTERS = {_REPO / "src" / "core" / "tools" / "registry.py"}


def _imports_package(tree: ast.AST) -> bool:
    """Any import of the package: ``import``, ``from ... import``, ``from src import compliance_testing``,
    or a string naming it (``importlib.import_module("src.compliance_testing")``)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(_PACKAGE):
                return True
            if node.module == "src" and any(a.name == "compliance_testing" for a in node.names):
                return True
        if isinstance(node, ast.Import) and any(a.name.startswith(_PACKAGE) for a in node.names):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(_PACKAGE):
            return True
    return False


def importers_of_package(roots: list[Path]) -> set[Path]:
    found = set()
    for root in roots:
        for path in root.rglob("*.py"):
            if _PACKAGE_DIR in path.parents:
                continue
            if _imports_package(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                found.add(path)
    return found


def test_only_the_install_hook_imports_the_controller_package() -> None:
    importers = importers_of_package([_REPO / "src", _REPO / "scripts"])
    assert importers == _ALLOWED_IMPORTERS, (
        f"{sorted(str(p.relative_to(_REPO)) for p in importers - _ALLOWED_IMPORTERS)} import {_PACKAGE}; "
        "only src/core/tools/registry.py::_install_compliance_testing may, after the runtime setting is checked"
    )


def test_the_guard_sees_a_second_importer(tmp_path: Path) -> None:
    (tmp_path / "leak.py").write_text("from src.compliance_testing import TOOL_NAME\n", encoding="utf-8")
    (tmp_path / "leak2.py").write_text("import src.compliance_testing.controller\n", encoding="utf-8")
    (tmp_path / "leak3.py").write_text("from src import compliance_testing\n", encoding="utf-8")
    (tmp_path / "leak4.py").write_text(
        "import importlib\nimportlib.import_module('src.compliance_testing')\n", encoding="utf-8"
    )
    (tmp_path / "clean.py").write_text("from src.core import config\n", encoding="utf-8")
    assert importers_of_package([tmp_path]) == {tmp_path / f"leak{n}.py" for n in ("", "2", "3", "4")}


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
