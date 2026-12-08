"""``Product.effective_implementation_config``: what a product's GAM configuration resolves to.

A pure function of two transient model instances, so the real property runs with no
database. The create path's use of it is graded in
``tests/integration/test_gam_inventory_profile_line_item.py``.
"""

from src.core.database.models import InventoryProfile, Product


def _product(implementation_config: dict | None, profile: InventoryProfile | None = None) -> Product:
    product = Product(product_id="prod_1", implementation_config=implementation_config)
    if profile is not None:
        product.inventory_profile_id = 1
        product.inventory_profile = profile
    return product


def test_profile_inventory_overlays_the_products_own_config():
    """The profile supplies the inventory; every other key the product configured survives."""
    profile = InventoryProfile(
        inventory_config={"ad_units": ["111"], "placements": ["32261394"], "include_descendants": False}
    )
    own = {
        "priority": 6,
        "line_item_type": "STANDARD",
        "supported_format_types": ["display"],
        "targeted_ad_unit_ids": ["stale_unit"],
        "targeted_placement_ids": ["stale_placement"],
        "include_descendants": True,
    }

    assert _product(own, profile).effective_implementation_config == {
        "priority": 6,
        "line_item_type": "STANDARD",
        "supported_format_types": ["display"],
        "targeted_ad_unit_ids": ["111"],
        "targeted_placement_ids": ["32261394"],
        "include_descendants": False,
    }


def test_profile_inventory_defaults_when_the_profile_names_none():
    """A profile with no inventory keys resolves to empty lists, with descendants included."""
    config = _product({"priority": 8}, InventoryProfile(inventory_config={})).effective_implementation_config

    assert config == {
        "priority": 8,
        "targeted_ad_unit_ids": [],
        "targeted_placement_ids": [],
        "include_descendants": True,
    }


def test_profile_overlay_does_not_write_back_to_the_products_column():
    """The overlay is a new dict: the product's stored config keeps its own inventory."""
    own = {"priority": 6, "targeted_ad_unit_ids": ["own_unit"]}
    product = _product(own, InventoryProfile(inventory_config={"ad_units": ["111"]}))

    _ = product.effective_implementation_config

    assert product.implementation_config == {"priority": 6, "targeted_ad_unit_ids": ["own_unit"]}


def test_without_a_profile_the_products_own_config_is_the_answer():
    own = {"priority": 6, "targeted_ad_unit_ids": ["own_unit"]}

    assert _product(own).effective_implementation_config == own
    assert _product(None).effective_implementation_config == {}
