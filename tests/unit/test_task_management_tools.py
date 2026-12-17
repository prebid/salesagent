"""Pure accepted-shape validation; wire behavior lives in the real task-review BDD.

The nine former controller/DB-mock cases are replaced assertion-for-assertion by
local-uc002-task-review-status on all four transports. Result/history controls use
an actual publisher-completed buy and its captured HTTP callback, not a fake row.
"""

import pytest
from pydantic import ValidationError

from tests.factories.request import CompleteTaskRequestFactory


def test_complete_task_rejects_invalid_status() -> None:
    with pytest.raises(ValidationError) as error:
        CompleteTaskRequestFactory.build(status="invalid_status")
    assert error.value.errors()[0]["loc"] == ("status",)
