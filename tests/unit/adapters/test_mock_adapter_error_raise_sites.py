"""A synchronous platform refusal preserves its booking-rejection taxonomy."""

from datetime import UTC, datetime

import pytest

from src.adapters.mock_ad_server import MockAdServer, MockProductConfig
from src.core.adapter_types import BuyToPlace, PackagePricing, PackageToPlace, PlanRefusal
from src.core.exceptions import AdCPMediaBuyRejectedError
from tests.factories import PrincipalFactory
from tests.factories.product import PricingOptionRequestFactory


def test_synchronous_booking_rejection_preserves_the_platform_reason():
    identity = PrincipalFactory.make_identity()
    adapter = MockAdServer(
        config={"test_behavior": {"reject_on_create": True, "rejection_reason": "Budget exceeds limits"}},
        principal=identity.principal,
        tenant_id=identity.tenant_id,
        order_name_template=None,
        tenant_ai_config=None,
    )
    adapter.connection_id = "route"
    package = PackageToPlace(
        package_id="one",
        product_id="product",
        name="Sidebar",
        delivery_type="guaranteed",
        product_config=MockProductConfig(),
        pricing=PackagePricing(option=PricingOptionRequestFactory.build()),
        budget=40,
        unit_cost=5,
        volume=8000,
    )
    buy = BuyToPlace(
        media_buy_id="buy",
        connection_id="route",
        advertiser_id="buyer",
        currency="USD",
        total_budget=40,
        start_time="asap",
        end_time=datetime(2030, 1, 1, tzinfo=UTC),
        packages=(package,),
    )
    plan = adapter.plan(buy)
    assert not isinstance(plan, PlanRefusal)
    with pytest.raises(AdCPMediaBuyRejectedError) as rejected:
        adapter.execute(plan)
    assert rejected.value.error_code == "MEDIA_BUY_REJECTED"
    assert rejected.value.details.rejection_reason == "Budget exceeds limits"
