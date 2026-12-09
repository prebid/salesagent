"""GH #2523: adapter construction has one identity-based entry point."""

import ast
from pathlib import Path

import pytest


@pytest.mark.arch_guard
def test_get_adapter_has_one_identity_based_entry_point():
    src = Path(__file__).resolve().parents[2] / "src"
    factories = []
    for path in sorted(src.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "get_adapter" not in source:
            continue
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and node.name == "get_adapter":
                factories.append((path.relative_to(src).as_posix(), [arg.arg for arg in node.args.args]))
    assert factories == [("core/helpers/adapter_helpers.py", ["identity"])]
