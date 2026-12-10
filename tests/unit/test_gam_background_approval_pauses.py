"""Pausing the line items of packages created paused, once their order is approved.

GAM refuses ``PauseLineItems`` on a line item of a draft order
(``LineItemOperationError.NOT_APPLICABLE``, observed 2026-12-03), so every path that
approves an order pauses these line items right after its approval: the adapter's create
path, the seller-approval path and the background approval job. All three call
``GAMOrdersManager.pause_created_paused_or_archive``.

WHY A UNIT TEST: the subject is one manager method. The only stub is the GAM SOAP client
(``stub_gam_client_manager``), which refuses a pause on a line item of an order that is not
approved, as GAM does. The stub network forbids driving the adapter's background approval
path, so a BDD scenario cannot reach the job.
"""

from typing import Any

from googleads import ad_manager

from src.adapters.gam.managers.orders import GAMOrdersManager
from tests.helpers.gam_client import gam_fault, stub_gam_client_manager


def _network_with_one_order_and_line_item() -> tuple[Any, GAMOrdersManager, str, str]:
    client_manager = stub_gam_client_manager()
    client = client_manager.get_client()
    (order,) = client.GetService("OrderService").createOrders([{"name": "order"}])
    (line_item,) = client.GetService("LineItemService").createLineItems([{"name": "li", "orderId": order["id"]}])
    return client, GAMOrdersManager(client_manager=client_manager), str(order["id"]), str(line_item["id"])


def _order_actions(client: Any) -> list[str]:
    calls = client.GetService("OrderService").performOrderAction.call_args_list
    return [call.args[0]["xsi_type"] for call in calls]


def _held_status(client: Any, line_item_id: str) -> str | None:
    statement = ad_manager.StatementBuilder().ToStatement()
    held = client.GetService("LineItemService").getLineItemsByStatement(statement)["results"]
    (line_item,) = [item for item in held if str(item["id"]) == line_item_id]
    return line_item.get("status")


def test_the_line_item_is_paused_once_the_order_is_approved() -> None:
    client, manager, order_id, line_item_id = _network_with_one_order_and_line_item()
    assert manager.approve_order(order_id, max_retries=1) is True

    assert manager.pause_created_paused_or_archive(order_id, [line_item_id]) is None

    assert _held_status(client, line_item_id) == "PAUSED"
    assert "ArchiveOrders" not in _order_actions(client)


def test_a_pause_gam_refuses_is_reported_and_the_order_is_archived() -> None:
    client, manager, order_id, line_item_id = _network_with_one_order_and_line_item()

    failure = manager.pause_created_paused_or_archive(order_id, [line_item_id])

    assert failure is not None and line_item_id in failure and "order archived: True" in failure
    assert _held_status(client, line_item_id) != "PAUSED"
    assert _order_actions(client) == ["ArchiveOrders"]


def test_a_pause_that_fails_once_is_tried_again_before_the_order_is_archived() -> None:
    client, manager, order_id, line_item_id = _network_with_one_order_and_line_item()
    assert manager.approve_order(order_id, max_retries=1) is True
    line_item_service = client.GetService("LineItemService")
    pause = line_item_service.performLineItemAction.side_effect
    answers = iter([gam_fault("QuotaError.EXCEEDED_QUOTA")])

    def fail_once(action, statement, *args, **kwargs):
        for fault in answers:
            raise fault
        return pause(action, statement, *args, **kwargs)

    line_item_service.performLineItemAction.side_effect = fail_once

    assert manager.pause_created_paused_or_archive(order_id, [line_item_id]) is None

    assert _held_status(client, line_item_id) == "PAUSED"
    assert "ArchiveOrders" not in _order_actions(client)


def test_an_order_with_no_paused_package_sends_gam_nothing() -> None:
    client, manager, order_id, _line_item_id = _network_with_one_order_and_line_item()

    assert manager.pause_created_paused_or_archive(order_id, []) is None

    client.GetService("LineItemService").performLineItemAction.assert_not_called()
    assert _order_actions(client) == []
