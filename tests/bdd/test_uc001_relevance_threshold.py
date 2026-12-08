"""BDD binding for UC-001 BR-RULE-005: the relevance threshold (#2822).

Binds inv-005-3 and the relevance_score partition and boundary outlines. Steps:
``tests/bdd/steps/domain/uc001_relevance.py`` plus the shared UC-001 ranking steps. The
threshold is implementation-only at the pinned 3.2.7; no storyboard grades it.
"""

from __future__ import annotations

from pytest_bdd import scenario

FEATURE = "features/BR-UC-001-discover-available-inventory.feature"


@scenario(FEATURE, "BR-RULE-005 INV-3 holds - no brief provided, no threshold applied")
def test_no_brief_no_threshold() -> None:
    """Without a brief, a product the ranker would score out is still returned."""


@scenario(FEATURE, "relevance_score partition validation - <partition>")
def test_relevance_partitions() -> None:
    """Above, below, and with no ranking, graded on products[]."""


@scenario(FEATURE, "relevance_score boundary validation - <boundary_point>")
def test_relevance_boundaries() -> None:
    """0.1 is kept, 0.09 and 0.0 are dropped, and no brief keeps everything."""
