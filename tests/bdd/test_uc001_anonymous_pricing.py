"""BDD binding for UC-001 BR-RULE-004: anonymous discovery hides prices (#2822).

Binds inv-004, inv-004-2 and the anonymous_pricing partition and boundary outlines.
Steps: ``tests/bdd/steps/domain/uc001_anonymous_pricing.py`` plus the shared UC-001 steps.
Spec grounding at the pinned 3.2.7: get_products.mdx "Authentication Behavior" and
core/product.json (``pricing_options`` minItems 1). Ungraded by any storyboard.
"""

from __future__ import annotations

from pytest_bdd import scenario

FEATURE = "features/BR-UC-001-discover-available-inventory.feature"


@scenario(FEATURE, "BR-RULE-004 INV-1 holds - anonymous request, pricing suppressed")
def test_anonymous_pricing_suppressed() -> None:
    """An anonymous caller gets each option's metadata without its price."""


@scenario(FEATURE, "BR-RULE-004 INV-2 holds - authenticated request, full pricing retained")
def test_authenticated_pricing_retained() -> None:
    """An authenticated caller gets the seeded price."""


@scenario(FEATURE, "anonymous_pricing partition validation - <partition>")
def test_anonymous_pricing_partitions() -> None:
    """Authenticated and anonymous callers, graded on pricing_options."""


@scenario(FEATURE, "anonymous_pricing boundary validation - <boundary_point>")
def test_anonymous_pricing_boundaries() -> None:
    """Authenticated and anonymous callers at the boundary, graded on pricing_options."""
