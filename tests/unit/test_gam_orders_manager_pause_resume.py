"""A pause or a resume is a GAM line item ACTION, never a write to ``status``.

The GAM reference marks ``LineItem.status`` "This attribute is readonly" and names
``performLineItemAction`` with ``PauseLineItems`` / ``ResumeLineItems`` as the way to change
it. Writing ``status`` through ``updateLineItems`` is accepted by GAM and changes nothing,
so a buyer was told "paused" while the line item kept its status.
"""

from unittest.mock import ANY, MagicMock

import pytest

from src.adapters.gam.managers.orders import GAMOrdersManager


@pytest.fixture
def line_item_service():
    return MagicMock()


@pytest.fixture
def orders_manager(line_item_service):
    client_manager = MagicMock()
    client_manager.get_service.return_value = line_item_service
    return GAMOrdersManager(client_manager=client_manager, advertiser_id="1", trafficker_id="2")


def _line_item_status_is(line_item_service, status: str) -> None:
    line_item_service.getLineItemsByStatement.return_value = {"results": [{"id": 123456, "status": status}]}


def test_pause_performs_the_pause_action_and_never_writes_status(orders_manager, line_item_service) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 1}

    assert orders_manager.pause_line_item("123456") is True

    line_item_service.performLineItemAction.assert_called_once_with({"xsi_type": "PauseLineItems"}, ANY)
    line_item_service.updateLineItems.assert_not_called()


def test_resume_performs_the_resume_action_and_never_writes_status(orders_manager, line_item_service) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 1}

    assert orders_manager.resume_line_item("123456") is True

    line_item_service.performLineItemAction.assert_called_once_with({"xsi_type": "ResumeLineItems"}, ANY)
    line_item_service.updateLineItems.assert_not_called()


def test_the_action_names_the_one_line_item(orders_manager, line_item_service) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 1}

    orders_manager.pause_line_item("123456")

    (_action, statement), _kwargs = line_item_service.performLineItemAction.call_args
    assert "id = :lineItemId" in statement["query"]
    assert [value["value"]["value"] for value in statement["values"] if value["key"] == "lineItemId"] == [123456]


def test_a_pause_that_changes_nothing_succeeds_only_when_the_line_item_is_paused(
    orders_manager, line_item_service
) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 0}

    for paused_status in ("PAUSED", "PAUSED_INVENTORY_RELEASED"):
        _line_item_status_is(line_item_service, paused_status)
        assert orders_manager.pause_line_item("123456") is True

    _line_item_status_is(line_item_service, "DELIVERING")
    assert orders_manager.pause_line_item("123456") is False


def test_a_resume_that_changes_nothing_fails_while_the_line_item_is_still_paused(
    orders_manager, line_item_service
) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 0}

    for paused_status in ("PAUSED", "PAUSED_INVENTORY_RELEASED"):
        _line_item_status_is(line_item_service, paused_status)
        assert orders_manager.resume_line_item("123456") is False

    for running_status in ("READY", "DELIVERING", "DELIVERY_EXTENDED"):
        _line_item_status_is(line_item_service, running_status)
        assert orders_manager.resume_line_item("123456") is True


@pytest.mark.parametrize("status", ["INACTIVE", "DRAFT", "PENDING_APPROVAL", "COMPLETED", "ARCHIVED"])
def test_a_resume_that_changes_nothing_fails_on_a_line_item_that_does_not_run(
    orders_manager, line_item_service, status
) -> None:
    """Not paused is not the same as running: none of these statuses serves."""
    line_item_service.performLineItemAction.return_value = {"numChanges": 0}
    _line_item_status_is(line_item_service, status)

    assert orders_manager.resume_line_item("123456") is False


def test_a_gam_error_is_a_failed_pause(orders_manager, line_item_service) -> None:
    line_item_service.performLineItemAction.side_effect = RuntimeError("GAM refused the action")

    assert orders_manager.pause_line_item("123456") is False
    line_item_service.performLineItemAction.assert_called_once_with({"xsi_type": "PauseLineItems"}, ANY)


def test_an_action_that_changes_nothing_fails_when_the_line_item_is_not_found(
    orders_manager, line_item_service
) -> None:
    line_item_service.performLineItemAction.return_value = {"numChanges": 0}
    line_item_service.getLineItemsByStatement.return_value = {"results": []}

    assert orders_manager.pause_line_item("123456") is False
    assert orders_manager.resume_line_item("123456") is False


def test_pausing_the_line_items_created_paused_returns_the_ones_gam_did_not_pause(
    orders_manager, line_item_service
) -> None:
    """GAM refuses a pause on a line item of a draft order with ``NOT_APPLICABLE``."""

    def perform(_action, statement):
        (line_item_id,) = [value["value"]["value"] for value in statement["values"] if value["key"] == "lineItemId"]
        if line_item_id != 111:
            raise RuntimeError("[LineItemOperationError.NOT_APPLICABLE @ id]")
        return {"numChanges": 1}

    line_item_service.performLineItemAction.side_effect = perform

    assert orders_manager.pause_line_items_created_paused(["111", "222"]) == ["222"]
    assert orders_manager.pause_line_items_created_paused(["111"]) == []
    assert orders_manager.pause_line_items_created_paused([]) == []
