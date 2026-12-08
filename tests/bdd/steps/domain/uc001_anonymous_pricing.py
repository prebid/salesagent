"""UC-001 BR-RULE-004 steps: an authenticated buyer sees the prices anonymous discovery hides (#2822).

get_products.mdx "Authentication Behavior" at the pinned 3.2.7 gives an anonymous caller no
pricing and an authenticated one full pricing. The anonymous half is the shared
``every product should have pricing options without price values`` in ``uc001_discovery.py``;
this module adds the authenticated half. Ungraded by any storyboard beyond the presence check
of universal/schema-validation.
"""

from __future__ import annotations

from pytest_bdd import then

from tests.bdd.steps._outcome_helpers import wire_field
from tests.factories import PricingOptionFactory

#: The option the Background's product is seeded with: the factory's fixed USD CPM.
_SEEDED_OPTION = PricingOptionFactory.build()


@then("every product should retain its full pricing_options")
def then_pricing_retained(ctx: dict) -> None:
    """The Background's product carries its seeded option on the wire, fixed_price included."""
    actual = [
        [(option["pricing_option_id"], option.get("fixed_price")) for option in product["pricing_options"]]
        for product in wire_field(ctx, "products")
    ]
    expected = [[(_SEEDED_OPTION.pricing_option_id, float(_SEEDED_OPTION.rate))]]
    assert actual == expected, f"Expected pricing options {expected}, got {actual}"
