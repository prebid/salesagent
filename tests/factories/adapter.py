"""Complete detached adapter inputs for bridge and native planner checks."""

from datetime import UTC, datetime
from decimal import Decimal

import factory

from src.core.adapter_types import BuyToPlace, NoProductConfig, PackagePricing, PackageToPlace
from src.core.schemas.pricing import CpmPricingOption
from src.core.traffic_carrier import CreativeToTraffic, MediaRepresentation


class CreativeToTrafficFactory(factory.Factory):
    class Meta:
        model = CreativeToTraffic

    creative_id = factory.Sequence(lambda n: f"creative-{n}")
    format_kind = "image"
    representation = factory.LazyFunction(
        lambda: MediaRepresentation(asset_type="image", url="https://cdn.example/ad.png")
    )
    option_sizes = ()
    option_size_ranges = ()
    clickthrough_url = "https://advertiser.example/"


class PackageToPlaceFactory(factory.Factory):
    class Meta:
        model = PackageToPlace[NoProductConfig]

    package_id = factory.Sequence(lambda n: f"pkg-{n}")
    product_id = "product-a"
    name = "Banner"
    delivery_type = "guaranteed"
    product_config = factory.LazyFunction(NoProductConfig)
    pricing = factory.LazyFunction(
        lambda: PackagePricing(
            option=CpmPricingOption(pricing_option_id="fixed-cpm", currency="USD", fixed_price=Decimal("3.25"))
        )
    )
    budget = Decimal("32.50")
    unit_cost = Decimal("3.25")
    volume = 10000


class BuyToPlaceFactory(factory.Factory):
    class Meta:
        model = BuyToPlace[NoProductConfig]

    media_buy_id = "seller-buy"
    connection_id = "connection-a"
    advertiser_id = "test_adv"
    brand = factory.LazyFunction(lambda: {"domain": "advertiser.example"})
    po_number = "bridge-check"
    currency = "USD"
    total_budget = Decimal("32.50")
    start_time = "asap"
    end_time = datetime(2099, 1, 1, tzinfo=UTC)
    packages = factory.LazyFunction(lambda: (PackageToPlaceFactory.build(),))
