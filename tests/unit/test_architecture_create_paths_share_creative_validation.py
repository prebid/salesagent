"""Both seller approval modes must validate the same creatives before planning.

PR #1430 had separate validation on the pending and automatic paths. A single
unconditional call before planning protects both paths against that divergence.
"""

import ast
from pathlib import Path

import pytest

from tests.unit._architecture_helpers import parse_module

_MEDIA_BUY_CREATE = Path(__file__).resolve().parents[2] / "src" / "core" / "tools" / "media_buy_create.py"


def _validates_before_planning(tree: ast.Module) -> bool:
    """The controller obtains carriers directly from shared validation before its single planning call."""
    from tests.unit._architecture_helpers import iter_call_expressions

    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_create_media_buy_impl":
            impl = node
            break
    else:
        return False

    validators = list(iter_call_expressions(impl, name="_pre_validate_package_creatives"))
    plans = list(iter_call_expressions(impl, name="plan_bookings"))
    if len(validators) != 1 or len(plans) != 1:
        return False
    validator, plan = validators[0], plans[0]
    if any(validator in ast.walk(branch) for branch in ast.walk(impl) if isinstance(branch, ast.If)):
        return False
    for node in ast.walk(impl):
        for _, statements in ast.iter_fields(node):
            if not isinstance(statements, list):
                continue
            for index, statement in enumerate(statements):
                if not isinstance(statement, ast.Assign) or statement.value is not validator:
                    continue
                bound = {target.id for target in statement.targets if isinstance(target, ast.Name)}
                return any(
                    isinstance(later, ast.Assign) and isinstance(later.value, ast.Await) and later.value.value is plan
                    for later in statements[index + 1 :]
                ) and any(
                    kw.arg == "carriers" and isinstance(kw.value, ast.Name) and kw.value.id in bound
                    for kw in plan.keywords
                )
    return False


@pytest.mark.arch_guard
def test_both_create_paths_validate_creatives_before_planning():
    assert _validates_before_planning(parse_module(_MEDIA_BUY_CREATE))


@pytest.mark.arch_guard
@pytest.mark.parametrize(
    "body",
    [
        "if manual_approval_required:\n        carriers = _pre_validate_package_creatives()\n    plans = await plan_bookings(carriers=carriers)",
        "plans = await plan_bookings(carriers=carriers)\n    carriers = _pre_validate_package_creatives()",
        "carriers = _pre_validate_package_creatives()\n    plans = await plan_bookings(carriers=other)",
    ],
)
def test_detector_refuses_conditional_late_or_unused_validation(body):
    assert not _validates_before_planning(ast.parse(f"async def _create_media_buy_impl():\n    {body}"))
