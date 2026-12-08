"""The native GAM product template is typed without legacy connection/pricing facts.

RFC #2529 sections 3–4 own this internal contract (ungraded upstream). Native
priority ranges are Google's pinned-v202602 LineItem.priority table; permission
to edit priority on a network is a separate vendor observation, not inferred here.
"""

import pytest
from pydantic import ValidationError

from src.adapters.gam.pricing_compatibility import PricingCompatibility
from src.core.adapter_types import ProductConfig


def _product_config(**overrides):
    from src.adapters.gam_implementation_config_schema import GAMProductConfig

    return GAMProductConfig(
        targeted_ad_unit_ids=("123",),
        creative_placeholders=(),
        **overrides,
    )


def test_native_product_template_uses_the_shared_strict_frozen_config() -> None:
    config = _product_config()

    assert isinstance(config, ProductConfig)
    assert config.priority is None
    assert config.line_item_type is None
    assert config.targeted_ad_unit_ids == ["123"]
    with pytest.raises(ValidationError, match="frozen_instance"):
        config.include_descendants = False


@pytest.mark.parametrize("line_item_type", PricingCompatibility.COMPATIBILITY_MATRIX)
def test_native_product_template_accepts_every_type_the_pricing_reader_can_select(line_item_type: str) -> None:
    assert _product_config(line_item_type=line_item_type).line_item_type == line_item_type


@pytest.mark.parametrize(
    "field",
    [
        "order_name_template",
        "applied_team_ids",
        "cost_type",
        "primary_goal_type",
        "primary_goal_unit_type",
        "unknown_template_field",
    ],
)
def test_native_product_template_rejects_facts_owned_by_connection_or_pricing(field: str) -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        _product_config(**{field: "not-a-product-fact"})


@pytest.mark.parametrize("ad_unit_id", ["home-page", "12.3", "", "-12"])
def test_native_product_template_refuses_non_numeric_inventory_ids(ad_unit_id: str) -> None:
    from src.adapters.gam_implementation_config_schema import GAMProductConfig

    with pytest.raises(ValidationError):
        GAMProductConfig(targeted_ad_unit_ids=(ad_unit_id,), creative_placeholders=())


@pytest.mark.parametrize(
    ("pricing_model", "is_guaranteed", "configured_type", "priority", "expected"),
    [
        ("cpm", True, "STANDARD", 7, ("STANDARD", 7, "LIFETIME", "IMPRESSIONS")),
        ("cpc", False, "PRICE_PRIORITY", 13, ("PRICE_PRIORITY", 13, "LIFETIME", "CLICKS")),
        ("flat_rate", False, "SPONSORSHIP", 3, ("SPONSORSHIP", 3, "DAILY", "IMPRESSIONS")),
        ("vcpm", False, "PRICE_PRIORITY", 9, ("STANDARD", 9, "LIFETIME", "VIEWABLE_IMPRESSIONS")),
        ("cpm", False, None, None, ("PRICE_PRIORITY", 12, "LIFETIME", "IMPRESSIONS")),
    ],
)
def test_native_priority_is_resolved_once_after_line_item_type_selection(
    pricing_model: str, is_guaranteed: bool, configured_type: str | None, priority: int | None, expected: tuple
) -> None:
    result = PricingCompatibility.plan_line_item(
        pricing_model,
        is_guaranteed=is_guaranteed,
        implementation_config={"line_item_type": configured_type},
        product_id="product-a",
        priority=priority,
    )

    assert (result.line_item_type, result.priority, result.goal_type, result.unit_type) == expected


@pytest.mark.parametrize(
    ("pricing_model", "configured_type", "priority"),
    [("cpm", "STANDARD", 5), ("cpm", "PRICE_PRIORITY", 10), ("flat_rate", "SPONSORSHIP", 6)],
)
def test_native_priority_cannot_escape_the_selected_type_range(
    pricing_model: str, configured_type: str, priority: int
) -> None:
    from src.core.exceptions import AdCPConfigurationError

    with pytest.raises(AdCPConfigurationError):
        PricingCompatibility.plan_line_item(
            pricing_model,
            is_guaranteed=False,
            implementation_config={"line_item_type": configured_type},
            product_id="product-a",
            priority=priority,
        )


def test_legacy_implicit_priority_is_not_reinterpreted_as_native_override() -> None:
    result = PricingCompatibility.plan_line_item(
        "cpm",
        is_guaranteed=False,
        implementation_config={"line_item_type": "PRICE_PRIORITY", "priority": 8},
        product_id="legacy-product",
    )

    assert result.priority == 12


def test_native_product_template_refuses_non_numeric_label_ids() -> None:
    with pytest.raises(ValidationError):
        _product_config(competitive_exclusion_labels=["bad"])


def test_advertised_support_follows_the_native_readers(monkeypatch) -> None:
    from src.adapters.gam.buy_plan import TARGETING_HANDLERS
    from src.adapters.google_ad_manager import GoogleAdManager

    monkeypatch.delitem(TARGETING_HANDLERS, "geo_regions")
    monkeypatch.setattr(PricingCompatibility, "ADCP_TO_GAM_COST_TYPE", {"cpc": "CPC"})

    capabilities = GoogleAdManager.get_targeting_capabilities()
    assert capabilities.geo_countries is True
    assert capabilities.geo_regions is False
    assert capabilities.nielsen_dma is True
    assert GoogleAdManager.get_supported_pricing_models() == {"cpc"}
