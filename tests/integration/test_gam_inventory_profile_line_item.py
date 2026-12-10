"""A GAM product whose inventory comes from an inventory profile can be bought (#2273).

``Product.effective_implementation_config`` used to REPLACE the product's GAM config with the
profile's three inventory keys. The orchestrator's GAM gate then refused the buy for want of
``priority``, and had it passed, the line item would have lost every other setting the product
configured. The real create path runs here: ``_create_media_buy_impl`` and the real
``GoogleAdManager`` adapter, with only Google's SOAP client stood in
(``GamSellerMixin.sell_through_gam``).
"""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.repositories.product import ProductRepository
from src.core.schemas import CreateMediaBuyRequest
from tests.factories import InventoryProfileFactory
from tests.factories.product import default_publisher_properties
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv

_PROFILE_PLACEMENT_ID = "32261394"


def _future(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


@pytest.mark.requires_db
def test_profile_product_books_profile_inventory_with_its_own_line_item_settings(integration_db):
    with MediaBuyTransactionEnv() as env:
        tenant, _principal, product, pricing_option = env.setup_media_buy_data()
        env.sell_through_gam(
            advertiser_id="5000001",
            products=[product],
            # A setting only the product's own implementation_config carries: its default
            # line item type for this non-guaranteed CPM product would be PRICE_PRIORITY.
            implementation_config={"line_item_type": "BULK"},
        )
        profile = InventoryProfileFactory(
            tenant=tenant,
            inventory_config={"ad_units": [], "placements": [_PROFILE_PLACEMENT_ID], "include_descendants": True},
            format_ids=product.format_ids,
            publisher_properties=default_publisher_properties(),
        )
        ProductRepository(env.get_session(), tenant.tenant_id).update_fields(
            product.product_id, inventory_profile_id=profile.id
        )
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
                        "pacing": "asap",
                        "pricing_option_id": pricing_option.pricing_option_id,
                    }
                ],
                idempotency_key="gam-inventory-profile-line-item",
            )
        )

        line_items = [
            (item["targeting"]["inventoryTargeting"], item["lineItemType"])
            for item in env.gam_objects_sent("LineItemService", "createLineItems")
        ]

    # The profile's inventory, and nothing of the product's own ad unit; the product's line
    # item type.
    assert line_items == [({"targetedPlacementIds": [int(_PROFILE_PLACEMENT_ID)]}, "BULK")]
