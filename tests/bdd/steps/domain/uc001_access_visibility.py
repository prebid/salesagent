"""UC-001 BR-RULE-003 steps: which principals see a product with allowed_principal_ids (#2822).

``allowed_principal_ids`` is implementation-only (not in AdCP 3.2.7) and ungraded by any
storyboard. A restricted product is silently left out of products[] for a caller outside its
list, and for an anonymous caller (get_products.mdx "Authentication Behavior" makes anonymous
discovery show public inventory only). The Thens are the shared ``the discovery result
should be ...`` in ``uc001_discovery.py``, which reads products[] off the wire.
"""

from __future__ import annotations

from pytest_bdd import given, parsers

from tests.bdd.steps.domain.uc001_discovery import _CATALOG, _add_catalog_product

#: The caller every UC-001 scenario authenticates as: the principal the Background seeds
#: (``uc_get_products_inventory.given_tenant``), whose token the env presents.
_CALLER = "test_principal"

#: allowed_principal_ids of the second catalog product, by the sentence that names it.
_RESTRICTIONS: dict[str, list[str] | None] = {
    "with allowed_principal_ids null": None,
    "with an empty allowed_principal_ids list": [],
    "restricted to the Buyer": [_CALLER],
}


@given(
    parsers.re(
        r"the catalog also contains a product (?P<restriction>with allowed_principal_ids null"
        r"|with an empty allowed_principal_ids list|restricted to the Buyer)$"
    )
)
def given_product_with_principal_restriction(ctx: dict, restriction: str) -> None:
    """The second catalog product, with the allowed_principal_ids the sentence names."""
    product_id, name = _CATALOG[1]
    _add_catalog_product(ctx, product_id, name, allowed_principal_ids=_RESTRICTIONS[restriction])
