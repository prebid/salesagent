"""BDD binding for UC-001 BR-RULE-003: allowed_principal_ids visibility (#2822).

Binds inv-003-2v, inv-003-3, inv-003-4v and the allowed_principal_ids partition and boundary
outlines. Steps: ``tests/bdd/steps/domain/uc001_access_visibility.py`` plus the shared UC-001
steps. allowed_principal_ids is implementation-only at the pinned 3.2.7 (no schema field);
anonymous visibility follows get_products.mdx "Authentication Behavior". No storyboard
grades these.
"""

from __future__ import annotations

from pytest_bdd import scenario

FEATURE = "features/BR-UC-001-discover-available-inventory.feature"


@scenario(FEATURE, "BR-RULE-003 INV-2 violated - principal NOT in allowed list")
def test_principal_outside_allow_list_sees_no_restricted_product() -> None:
    """A product restricted to another principal is left out, with no error."""


@scenario(FEATURE, "BR-RULE-003 INV-3 holds - no allowed_principal_ids restriction")
def test_unrestricted_product_visible() -> None:
    """A product with no allowed_principal_ids is returned."""


@scenario(FEATURE, "BR-RULE-003 INV-4 violated - anonymous request with restricted product")
def test_anonymous_sees_no_restricted_product() -> None:
    """An anonymous caller does not see a restricted product."""


@scenario(FEATURE, "allowed_principal_ids partition validation - <partition>")
def test_principal_restriction_partitions() -> None:
    """Null, empty, in-list, not-in-list and anonymous restrictions, graded on products[]."""


@scenario(FEATURE, "allowed_principal_ids boundary validation - <boundary_point>")
def test_principal_restriction_boundaries() -> None:
    """The allowed_principal_ids boundaries, graded on products[]."""
