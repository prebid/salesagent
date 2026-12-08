"""BDD binding for UC-001 authentication and brand-policy refusals (#2822).

Binds ext-b, ext-c and the brand_manifest_policy boundary outline, scenario by scenario, on
the steps the bound brand-policy partition already uses (``tests/bdd/steps/domain/uc001_discovery.py``).
Spec grounding at the pinned 3.2.7: get_products.mdx "Authentication Behavior" and
"Error Handling", and enums/error-code.json for AUTH_MISSING and PERMISSION_DENIED. The
brand policy is seller configuration (implementation-only); no storyboard grades these.
"""

from __future__ import annotations

from pytest_bdd import scenario

FEATURE = "features/BR-UC-001-discover-available-inventory.feature"


@scenario(FEATURE, "Extension *b - authentication required but caller is anonymous")
def test_require_auth_refuses_anonymous() -> None:
    """require_auth refuses a caller with no credential: AUTH_MISSING with a suggestion."""


@scenario(FEATURE, "Extension *c - brand required but not provided")
def test_require_brand_refuses_missing_brand() -> None:
    """require_brand refuses a request without a brand: PERMISSION_DENIED with a suggestion."""


@scenario(FEATURE, "brand_manifest_policy boundary validation - <boundary_point>")
def test_brand_policy_boundaries() -> None:
    """Each policy at the edge of its condition: served, or refused with its wire code."""
