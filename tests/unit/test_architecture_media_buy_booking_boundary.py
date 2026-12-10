"""The application dispatches media-buy operations through the RFC #2529 contract."""

import ast

from tests.unit._architecture_helpers import REPO_ROOT, iter_module_trees

_RFC_OPERATIONS = {
    "sync_catalog": (),
    "plan": ("buy",),
    "execute": ("plan",),
    "plan_update": ("placed", "changes"),
    "execute_update": ("plan",),
    "plan_creatives": ("placed", "assignments"),
    "execute_creatives": ("plan",),
    "report": ("placed", "period"),
    "snapshot": ("placed",),
}
_RETIRED = {"create_media_buy", "create_media_buy_with_rollback", "validate_media_buy_request"}


def test_adapter_operations_have_the_rfc_signatures():
    """Vendor setup belongs inside the adapter, never in additional call arguments."""
    from inspect import isabstract, signature

    from collections.abc import MutableMapping

    from src.adapters import ADAPTER_REGISTRY
    from src.adapters.base import AdServerAdapter

    assert _RFC_OPERATIONS.keys() == AdServerAdapter.__abstractmethods__
    assert not isinstance(ADAPTER_REGISTRY, MutableMapping), "The adapter registry is read-only (RFC #2529 §3)"
    implementations = set(ADAPTER_REGISTRY.values())
    assert all(issubclass(cls, AdServerAdapter) for cls in implementations)
    assert implementations
    assert not [cls.__name__ for cls in implementations if isabstract(cls)]
    for cls in implementations:
        assert not (_RETIRED & set(dir(cls))), cls.__name__
    from src.adapters import get_adapter_class

    assert all(get_adapter_class(key) is cls for key, cls in ADAPTER_REGISTRY.items())
    for operation, arguments in _RFC_OPERATIONS.items():
        declared = signature(getattr(AdServerAdapter, operation)).parameters
        assert tuple(declared) == ("self", *arguments)
        for cls in implementations:
            concrete = signature(getattr(cls, operation)).parameters
            assert [(p.name, p.kind, p.default) for p in concrete.values()] == [
                (p.name, p.kind, p.default) for p in declared.values()
            ], f"{cls.__name__}.{operation}"


def test_media_buy_tools_do_not_reach_into_vendor_managers():
    tools = REPO_ROOT / "src/core/tools"
    paths = [
        *tools.glob("media_buy_*.py"),
        tools / "_adapter_booking.py",
        tools / "_creative_trafficking.py",
        tools / "_creative_delivery.py",
    ]
    paths.extend((REPO_ROOT / "src/services").glob("*approval_service.py"))
    smoke = REPO_ROOT / "tests/manual/_gam_smoke_helpers.py"
    for path in [smoke, *sorted((REPO_ROOT / "src/adapters").rglob("*.py"))]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in _RETIRED, f"{path.relative_to(REPO_ROOT)}:{node.lineno} {node.func.attr}"
    violations = []
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.stmt, ast.expr)) and _is_vendor_access(node):
                violations.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: {ast.unparse(node)}")
    assert not violations, "\n".join(violations)


def test_only_the_shared_booking_service_invokes_the_booking_operations():
    tools = REPO_ROOT / "src/core/tools"
    calls = {operation: [] for operation in ("plan", "execute")}
    for path in (
        tools / "media_buy_create.py",
        tools / "_adapter_booking.py",
        REPO_ROOT / "src/services/order_approval_service.py",
    ):
        for function in ast.walk(ast.parse(path.read_text())):
            if not isinstance(function, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in calls:
                    calls[node.func.attr].append((path.name, function.name))
    assert calls == {
        "plan": [("_adapter_booking.py", "plan_booking")],
        "execute": [("_adapter_booking.py", "execute_bookings")],
    }


def _is_vendor_access(node: ast.AST) -> bool:
    managers = {
        "orders_manager",
        "creatives_manager",
        "requires_activation_approval",
        "requires_order_approval_polling",
    }
    if isinstance(node, ast.Attribute):
        return node.attr in managers | _RETIRED or (
            node.attr == "__class__" and isinstance(node.value, ast.Name) and node.value.id == "adapter"
        )
    if isinstance(node, ast.ImportFrom):
        return bool(
            node.module
            and node.module.startswith("src.adapters.")
            and node.module not in {"src.adapters.base", "src.adapters.constants"}
        )
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in {"getattr", "hasattr"} and len(node.args) >= 2:
            receiver, name = node.args[:2]
            if isinstance(receiver, ast.Name) and receiver.id in {"adapter", "executor"}:
                return True
            return isinstance(name, ast.Constant) and name.value in managers
    return False


def test_only_the_native_gam_executor_creates_orders_and_line_items():
    calls = [
        (node.func.attr, path)
        for tree, path in iter_module_trees([REPO_ROOT / "src/adapters"])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"createOrders", "createLineItems"}
    ]
    owner = "src/adapters/gam/buy_execution.py"
    assert sorted(calls) == [("createLineItems", owner), ("createOrders", owner)]
