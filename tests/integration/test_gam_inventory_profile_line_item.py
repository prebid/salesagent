"""A GAM product whose inventory comes from an inventory profile can be bought (#2273, #2802).

``Product.effective_implementation_config`` used to REPLACE the product's GAM config with the
profile's three inventory keys. The orchestrator's GAM gate then refused the buy for want of
``priority``, and had it passed, the line item would have lost every other setting the product
configured. The real create path runs here: ``_create_media_buy_impl`` and the real
``GoogleAdManager`` adapter, with only Google's SOAP client stood in
(``GamSellerMixin.sell_through_gam``).

A product can also carry ``ProductInventoryMapping`` rows (#2802). The profile wins over them,
because the profile's inventory is what the product is sold with; the rows apply only to a
product with no profile. ``GAMInventoryService.resolve_line_item_config`` states that once.
"""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.schemas import CreateMediaBuyRequest
from tests.factories import GAMInventoryFactory, InventoryProfileFactory, ProductInventoryMappingFactory
from tests.factories.product import default_publisher_properties
from tests.harness.media_buy_create import MediaBuyCreateEnv

_PROFILE_PLACEMENT_ID = "32261394"
_MAPPED_AD_UNIT_ID = "44410001"
_MAPPED_PLACEMENT_ID = "44420002"


def _future(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _sell_with_profile(env: MediaBuyCreateEnv, tenant, product) -> None:
    """Link *product* to an inventory profile whose inventory is one placement."""
    profile = InventoryProfileFactory(
        tenant=tenant,
        inventory_config={"ad_units": [], "placements": [_PROFILE_PLACEMENT_ID], "include_descendants": True},
        format_ids=product.format_ids,
        publisher_properties=default_publisher_properties(),
    )
    product.inventory_profile_id = profile.id


def _map_inventory(tenant, product) -> None:
    """Assign *product* one synced ad unit and one synced placement through mapping rows."""
    for inventory_type, inventory_id in (("ad_unit", _MAPPED_AD_UNIT_ID), ("placement", _MAPPED_PLACEMENT_ID)):
        GAMInventoryFactory(tenant_id=tenant.tenant_id, inventory_type=inventory_type, inventory_id=inventory_id)
        ProductInventoryMappingFactory(product=product, inventory_type=inventory_type, inventory_id=inventory_id)


def _buy_and_read_line_items(env: MediaBuyCreateEnv, product, pricing_option, idempotency_key: str) -> list:
    """Buy *product* and return each line item GAM was sent, as (inventoryTargeting, lineItemType)."""
    env._commit_factory_data()
    env.call_impl(
        req=CreateMediaBuyRequest(
            account={"account_id": "acct_test"},
            brand={"domain": "testbrand.com"},
            start_time=_future(1),
            end_time=_future(8),
            packages=[
                {
                    "product_id": product.product_id,
                    "budget": 5000.0,
                    "pricing_option_id": pricing_option.pricing_option_id,
                }
            ],
            idempotency_key=idempotency_key,
        )
    )
    return [
        (item["targeting"]["inventoryTargeting"], item["lineItemType"])
        for item in env.gam_objects_sent("LineItemService", "createLineItems")
    ]


def _sell_through_gam(env: MediaBuyCreateEnv, product) -> None:
    env.sell_through_gam(
        advertiser_id="5000001",
        products=[product],
        # A setting only the product's own implementation_config carries: its default
        # line item type for this non-guaranteed CPM product would be PRICE_PRIORITY.
        implementation_config={"line_item_type": "BULK"},
    )


@pytest.mark.requires_db
def test_profile_product_books_profile_inventory_with_its_own_line_item_settings(integration_db):
    with MediaBuyCreateEnv() as env:
        tenant, _principal, product, pricing_option = env.setup_media_buy_data()
        _sell_through_gam(env, product)
        _sell_with_profile(env, tenant, product)

        line_items = _buy_and_read_line_items(env, product, pricing_option, "gam-inventory-profile-line-item")

    # The profile's inventory, and nothing of the product's own ad unit; the product's line
    # item type.
    assert line_items == [({"targetedPlacements": [{"placementId": _PROFILE_PLACEMENT_ID}]}, "BULK")]


@pytest.mark.requires_db
def test_profile_wins_over_product_inventory_mapping_rows(integration_db):
    with MediaBuyCreateEnv() as env:
        tenant, _principal, product, pricing_option = env.setup_media_buy_data()
        _sell_through_gam(env, product)
        _sell_with_profile(env, tenant, product)
        _map_inventory(tenant, product)

        line_items = _buy_and_read_line_items(env, product, pricing_option, "gam-profile-wins-over-mappings")

    # The profile's placement only: the mapped ad unit and placement are not booked.
    assert line_items == [({"targetedPlacements": [{"placementId": _PROFILE_PLACEMENT_ID}]}, "BULK")]


@pytest.mark.requires_db
def test_product_without_profile_books_its_mapping_rows(integration_db):
    with MediaBuyCreateEnv() as env:
        tenant, _principal, product, pricing_option = env.setup_media_buy_data()
        _sell_through_gam(env, product)
        _map_inventory(tenant, product)

        line_items = _buy_and_read_line_items(env, product, pricing_option, "gam-mapping-rows-line-item")

    # With no profile, the mapping rows replace the product's own ad unit.
    assert line_items == [
        (
            {
                "targetedAdUnits": [{"adUnitId": _MAPPED_AD_UNIT_ID, "includeDescendants": True}],
                "targetedPlacements": [{"placementId": _MAPPED_PLACEMENT_ID}],
            },
            "BULK",
        )
    ]
