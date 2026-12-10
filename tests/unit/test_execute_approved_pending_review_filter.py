"""Unit test: a creative that is not cleared to serve holds the buy.

``execute_approved_media_buy`` now owns the creative gate (it moved out of the three
admin routes, which had three disagreeing copies of it). The gate asks
``CreativeAssignmentRepository.unapproved_creative_ids``, which treats only
``approved`` and ``active`` as cleared — so a ``pending_review`` creative holds the
buy at ``PENDING_CREATIVES`` and the ad server is never contacted at all.

THE SUBJECT CHANGED, and the reader should know why. This test used to assert that a
``pending_review`` creative was merely skipped from the adapter's asset list while the
buy went ahead (prebid#1038). That skip lives further down the same function, past the
adapter call — and it is now unreachable from here, because the gate returns first.
Asserting "the upload did not happen" against the current code would pass no matter
what: nothing downstream of the gate runs. So the assertion below is the gate's own
outcome plus the ad-server boundary, which is what actually decides it.
"""

from unittest.mock import MagicMock, patch

from src.core.database.repositories.creative import CreativeAssignmentRepository
from src.core.tools.media_buy_create import ApprovalOutcome, execute_approved_media_buy


def test_pending_review_creative_holds_the_buy():
    """The actual gate must name the uncleared creative and reach no adapter."""
    unit = MagicMock()
    unit.__enter__.return_value = unit
    buy = unit.media_buys.get_by_id.return_value
    buy.media_buy_id = "mb_1"
    buy.principal_id = "p1"
    buy.status = "pending_approval"
    unit.assignments = CreativeAssignmentRepository(unit.session, "t1")
    assignment = MagicMock(creative_id="cre_pending", package_id="pkg_1")
    creative = MagicMock(creative_id="cre_pending", status="pending_review")
    unit.session.scalars.return_value.all.side_effect = [[assignment], [creative]]
    unit.media_buys.update_status.return_value = None

    with (
        patch("src.core.database.repositories.MediaBuyUoW", return_value=unit),
        patch("src.core.tools.media_buy_create.get_adapter") as get_adapter,
    ):
        result = execute_approved_media_buy("mb_1", "t1", approved_by="approver@example.com")

    assert result.outcome is ApprovalOutcome.HELD_PENDING_CREATIVES
    assert result.error is not None
    assert [problem.subject_id for problem in result.error.details.problems] == ["cre_pending"]
    get_adapter.assert_not_called()
