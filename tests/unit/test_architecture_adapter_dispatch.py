"""GH #2523: adapter selection and concrete construction belong in src/adapters."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src import adapters
from src.adapters.sandbox import SandboxAdapter

SRC = Path(__file__).resolve().parents[2] / "src"
REGISTERED_CLASSES = set(adapters.ADAPTER_REGISTRY.values())
CLASS_NAMES = {cls.__name__ for cls in REGISTERED_CLASSES | {SandboxAdapter}}
CLASS_NAMES.update(
    name for name, value in vars(adapters).items() if isinstance(value, type) and value in REGISTERED_CLASSES
)


def _literal_keys(node: ast.expr) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return {value for elt in node.elts for value in _literal_keys(elt)}
    return set()


def _branches_on_adapter(node: ast.Compare) -> bool:
    left = node.left
    for op, right in zip(node.ops, node.comparators, strict=True):
        # A mapping can contain vendor data. Looking up whether it contains a key
        # is different from selecting behavior by comparing a value with vendor keys.
        literals = _literal_keys(right)
        if isinstance(op, ast.Eq | ast.NotEq):
            literals.update(_literal_keys(left))
        if literals & adapters.ADAPTER_REGISTRY.keys():
            return True
        if literals - {""} and any(
            isinstance(operand, ast.Attribute) and operand.attr in {"adapter_type", "adapter_key", "ad_server"}
            for operand in ast.walk(node)
        ):
            return True
        if literals & CLASS_NAMES and any(
            isinstance(n, ast.Attribute) and n.attr == "__name__" for n in ast.walk(node)
        ):
            return True
        left = right
    return False


def _violations(source: str) -> list[int]:
    tree = ast.parse(source)
    concrete_names = CLASS_NAMES.copy()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("src.adapters"):
            concrete_names.update(alias.asname or alias.name for alias in node.names if alias.name in CLASS_NAMES)

    def is_concrete(node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id in concrete_names) or (
            isinstance(node, ast.Attribute) and node.attr in CLASS_NAMES
        )

    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and (
            _branches_on_adapter(node)
            or any(
                isinstance(part, ast.Attribute) and part.attr == "key" and is_concrete(part.value)
                for part in ast.walk(node)
            )
        ):
            violations.append(node.lineno)
        elif isinstance(node, ast.MatchValue) and _literal_keys(node.value) & adapters.ADAPTER_REGISTRY.keys():
            violations.append(node.lineno)
        elif isinstance(node, ast.Call) and (
            is_concrete(node.func)
            or (
                isinstance(node.func, ast.Name)
                and node.func.id in {"isinstance", "issubclass"}
                and len(node.args) == 2
                and any(is_concrete(part) for part in ast.walk(node.args[1]))
            )
        ):
            violations.append(node.lineno)
    return sorted(set(violations))


@pytest.mark.arch_guard
def test_adapter_selection_belongs_to_the_registry():
    violations = [
        f"{path.relative_to(SRC.parent)}:{line}"
        for path in sorted(SRC.rglob("*.py"))
        if SRC / "adapters" not in path.parents
        for line in _violations(path.read_text(encoding="utf-8"))
    ]
    assert not violations, "Use the registered adapter's capabilities or contract methods:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("config.adapter_type in ('gam', 'mock')", [1]),
        ("'gam' == selected.lower()", [1]),
        ("match selected:\n case 'gam': pass", [2]),
        ("from src.adapters import GAMAdapter as Vendor\nisinstance(adapter, (Vendor, Other))", [2]),
        ("adapter.__class__.__name__ == 'GoogleAdManager'", [1]),
        ("from src.adapters import MockAdapter as Vendor\nVendor(config, principal)", [2]),
        ("config.adapter_type == 'creative_engine'", [1]),
        ("selected == GAMAdapter.key", [1]),
        ("isinstance(current, SandboxAdapter)", [1]),
        ("tenant.ad_server != ''", []),
        ("'gam' in platform_mappings", []),
        ("get_adapter_class('gam').capabilities", []),
        ("response.provider == 'publisher'", []),
    ],
)
def test_adapter_guard_distinguishes_dispatch_from_data(source, expected):
    assert _violations(source) == expected
