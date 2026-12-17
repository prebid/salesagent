"""The routine type-checker has no buyer wire, so BDD cannot reach its scope.

Run the real pinned checker with the real configuration in a minimal source tree.
No checker result or repository helper is replaced.
"""

import configparser
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT_FILES = (
    "src/probe.py",
    ".claude/scripts/probe.py",
    "scripts/probe.py",
    "tests/unit/test_gam_suite_network_preflight.py",
)


def _copy_typechecker_configuration(repo: Path, tree: Path) -> None:
    shutil.copy2(repo / "mypy.ini", tree / "mypy.ini")
    config = configparser.ConfigParser()
    config.read(repo / "mypy.ini")
    for plugin in config["mypy"]["plugins"].split(","):
        plugin = plugin.strip()
        if plugin.endswith(".py"):
            target = tree / plugin
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / plugin, target)


def _run_typecheck(tree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file=mypy.ini"],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize(
    "broken",
    [None, "scripts/probe.py", "tests/unit/test_gam_suite_network_preflight.py"],
    ids=["clean", "runner-script-error", "included-preflight-error"],
)
def test_routine_typecheck_grades_its_script_and_test_roots(tmp_path, broken):
    repo = Path(__file__).resolve().parents[2]
    _copy_typechecker_configuration(repo, tmp_path)
    for path in _ROOT_FILES:
        source = tmp_path / path
        source.parent.mkdir(parents=True, exist_ok=True)
        result = "1" if path == broken else "'ok'"
        source.write_text(f"def probe() -> str:\n    return {result}\n")

    done = _run_typecheck(tmp_path)

    output = done.stdout + done.stderr
    assert done.returncode == (1 if broken else 0), output
    if broken:
        assert f"{broken}:2:" in output, output
        assert "[return-value]" in output, output
        assert "Found 1 error in 1 file" in output, output
    else:
        count = len(list(tmp_path.rglob("*.py")))
        assert f"Success: no issues found in {count} source files" in output, output


@pytest.mark.parametrize(
    ("construction", "after", "error"),
    [
        ("Registry(retrieve=retrieve)", "", None),
        ("Registry(unknown=retrieve)", "", "[call-arg]"),
        ("Registry(retrieve=42)", "", "[arg-type]"),
        ("Registry(retrieve=retrieve)", "registry._retrieve = retrieve", "[misc]"),
    ],
    ids=["valid-retriever", "unknown-keyword", "invalid-retriever", "frozen-registry"],
)
def test_referencing_wrappers_preserve_the_real_attrs_contract(tmp_path, construction, after, error):
    repo = Path(__file__).resolve().parents[2]
    _copy_typechecker_configuration(repo, tmp_path)
    for path in _ROOT_FILES:
        source = tmp_path / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("")
    (tmp_path / "scripts/probe.py").write_text(
        "from referencing import Registry, Resource\n"
        "def retrieve(uri: str) -> Resource[dict[str, object]]:\n"
        "    return Resource.opaque({})\n"
        f"registry: Registry[dict[str, object]] = {construction}\n"
        f"{after}\n"
    )

    done = _run_typecheck(tmp_path)
    output = done.stdout + done.stderr
    assert done.returncode == (1 if error else 0), output
    if error:
        assert error in output, output
        assert "scripts/probe.py:" in output, output
    else:
        assert "Success: no issues found" in output, output
