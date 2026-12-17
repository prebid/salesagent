"""Pure row-label progression: an old review receipt cannot freeze a later state."""

from datetime import UTC, datetime

import pytest

from src.core.database.repositories.workflow import StepOrder
from tests.factories import WorkflowStepFactory


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("in_progress", "working"),
        ("completed", "completed"),
        ("failed", "failed"),
        ("rejected", "rejected"),
        ("unrecognized", "unknown"),
    ],
)
def test_saved_submitted_receipt_does_not_override_workflow_progression(status: str, expected: str) -> None:
    order = StepOrder(
        column="status",
        labels={
            "requires_approval": "input-required",
            "in_progress": "working",
            "completed": "completed",
            "failed": "failed",
            "rejected": "rejected",
        },
        unlabelled="unknown",
        seller_review_label="submitted",
    )
    step = WorkflowStepFactory.build(
        step_id="step_value_only",
        context=None,
        context_id="context_not_read",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        completed_at=None,
        status=status,
        owner="principal",
        response_data={"status": "submitted"},
    )
    assert order.label_for(step) == expected
