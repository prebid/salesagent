"""Pure detached update admission, shared by live GAM and sandbox."""

from src.adapters.gam.update_execution import plan_update
from src.core.adapter_types import Pause, Placement, PlanRefusal


def test_missing_detached_network_zone_is_a_configuration_refusal():
    placed = Placement(
        connection_id="conn", media_buy_id="buy", advertiser_id="9", order_id="7", line_items={"one": ("11",)}
    )
    plan = plan_update(placed, [Pause(paused=True)], None)
    assert isinstance(plan, PlanRefusal)
    assert [(problem.code, problem.field) for problem in plan.problems] == [
        ("CONFIGURATION_ERROR", "network_time_zone")
    ]


def test_unknown_native_package_is_refused_without_an_executable_plan():
    placed = Placement(
        connection_id="conn", media_buy_id="buy", advertiser_id="9", order_id="7", line_items={"one": ("11",)}
    )
    plan = plan_update(placed, [Pause(package_id="other", paused=True)], "UTC")
    assert isinstance(plan, PlanRefusal)
    assert [(problem.code, problem.field, problem.package_id) for problem in plan.problems] == [
        ("PACKAGE_NOT_FOUND", "package_id", "other")
    ]
