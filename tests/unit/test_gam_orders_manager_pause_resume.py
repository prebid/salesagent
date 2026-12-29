"""The statuses that count as "applied" after a GAM line item action.

A pure function: ``LineItemAction.applied_statuses``. When GAM answers a line item action with
``numChanges: 0``, the adapter reads the line item back and accepts the action only when the
status is one of these. What the adapter does with GAM's answers is graded by the scenarios in
``tests/bdd/features/local-gam-pause-resume.feature``.
"""

import pytest

from src.adapters.gam.utils.constants import LineItemAction


@pytest.mark.parametrize("status", ["PAUSED", "PAUSED_INVENTORY_RELEASED"])
def test_a_paused_line_item_counts_as_paused_and_not_as_resumed(status: str) -> None:
    assert status in LineItemAction.PAUSE.applied_statuses
    assert status not in LineItemAction.RESUME.applied_statuses


@pytest.mark.parametrize("status", ["READY", "DELIVERING", "DELIVERY_EXTENDED"])
def test_a_running_line_item_counts_as_resumed_and_not_as_paused(status: str) -> None:
    assert status in LineItemAction.RESUME.applied_statuses
    assert status not in LineItemAction.PAUSE.applied_statuses


@pytest.mark.parametrize("status", ["INACTIVE", "DRAFT", "PENDING_APPROVAL", "COMPLETED", "ARCHIVED"])
def test_a_line_item_that_neither_runs_nor_is_paused_counts_for_no_action(status: str) -> None:
    assert status not in LineItemAction.RESUME.applied_statuses
    assert status not in LineItemAction.PAUSE.applied_statuses
