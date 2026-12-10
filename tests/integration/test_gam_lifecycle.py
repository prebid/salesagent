"""Native GAM lifecycle effects; seller approval was decided before Activate.

The removed string-action/admin gates belonged to the old public adapter update
API. RFC2529 puts seller authorization in core, so no adapter admin flag or
submit_for_approval/approve_order string is preserved. Native Activate grades
actual approved readback for both guaranteed and non-guaranteed inventory.
The old classification test graded its own copied helper; this one reads the
production manager's held GAM records (HOUSE is non-guaranteed per current GAM).
"""

import pytest

from src.adapters.constants import UPDATE_ACTIONS
from src.core.adapter_types import Activate, Cancel, PlanRefusal
from tests.harness.gam_native import NativeGamEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_lifecycle_actions_exist_in_constants():
    for action in ("activate_order", "submit_for_approval", "approve_order", "archive_order"):
        assert action in UPDATE_ACTIONS
        assert isinstance(UPDATE_ACTIONS[action], str)


@pytest.mark.parametrize(
    "line_type,pricing_model,booked_type",
    [
        ("STANDARD", "cpm", "STANDARD"),
        ("SPONSORSHIP", "flat_rate", "SPONSORSHIP"),
        ("PRICE_PRIORITY", "cpm", "PRICE_PRIORITY"),
        ("HOUSE", "cpm", "PRICE_PRIORITY"),
        ("NETWORK", "flat_rate", "NETWORK"),
        ("BULK", "cpm", "BULK"),
    ],
)
def test_native_activation_and_guaranteed_classification_read_actual_vendor_state(
    integration_db, line_type, pricing_model, booked_type
):
    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(
            env.adapter.plan(env.display_buy(line_item_type=line_type, pricing_model=pricing_model))
        )
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        order["status"] = "DRAFT"
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        # Preserve main's billing rule: CPM HOUSE would carry no budget, so it auto-selects PRICE_PRIORITY.
        assert line["lineItemType"] == booked_type
        guaranteed, types = env.adapter._check_order_has_guaranteed_items(placed.order_id)
        expected = booked_type in {"STANDARD", "SPONSORSHIP"}
        assert guaranteed is expected
        assert types == ([booked_type] if expected else [])
        plan = env.adapter.plan_update(placed, [Activate()])
        assert not isinstance(plan, PlanRefusal), plan
        assert env.adapter.execute_update(plan) == placed
        assert order["status"] == "APPROVED"


def test_native_whole_placement_cancellation_archives_its_actual_order_and_lines(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy()))
        assert env.adapter.execute_update(env.adapter.plan_update(placed, [Cancel()])) == placed
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert order["isArchived"] is True
        assert line["isArchived"] is True


def test_failed_existing_activation_undo_reports_actual_disapproved_state(integration_db, caplog):
    from src.core.adapter_transaction import vendor_transaction
    from src.core.exceptions import AdCPInternalError

    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy()))
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        assert order["status"] == "DRAFT"
        with pytest.raises(AdCPInternalError):
            with vendor_transaction():
                env.adapter.execute_update(env.adapter.plan_update(placed, [Activate()]))
                raise RuntimeError("seller persistence refused")
        assert order["status"] == "DISAPPROVED"
        assert order["isArchived"] is False
        assert f"GAM restoration order_id={placed.order_id}" in caplog.text


def test_failed_owned_activation_undo_still_archives_owned_order_and_children(integration_db):
    from src.core.adapter_transaction import vendor_transaction
    from src.core.exceptions import AdCPInternalError

    with NativeGamEnv() as env:
        env.arrange()
        plan = env.adapter.plan(env.display_buy())
        with pytest.raises(AdCPInternalError):
            with vendor_transaction():
                placed = env.adapter.execute(plan)
                env.adapter.execute_update(env.adapter.plan_update(placed, [Activate()]))
                raise RuntimeError("seller persistence refused")
        [order] = env.client.created_objects[("OrderService", "createOrders")]
        [line] = env.client.created_objects[("LineItemService", "createLineItems")]
        assert order["status"] == "DISAPPROVED"
        assert order["isArchived"] is True
        assert line["status"] == "DISAPPROVED"
        assert line["isArchived"] is True
