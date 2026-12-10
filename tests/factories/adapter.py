"""Complete detached adapter inputs for bridge and native planner checks."""

from datetime import UTC, datetime
from decimal import Decimal

import factory

from src.adapters.gam_implementation_config_schema import CreativePlaceholder, GAMProductConfig
from src.adapters.mock_ad_server import MockConnectionConfig
from src.core.adapter_delivery import MediaBuyDeliveryInputs
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    Flight,
    NoProductConfig,
    PackagePricing,
    PackageToPlace,
)
from src.core.format_resolver import package_format_snapshot
from src.core.schemas import ReportingPeriod
from src.core.traffic_carrier import CreativeToTraffic, Html5BundleRepresentation, MediaRepresentation, TrafficSize
from tests.factories.product import PricingOptionRequestFactory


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


class PackagePricingFactory(factory.Factory):
    class Meta:
        model = PackagePricing

    option = factory.SubFactory(PricingOptionRequestFactory, pricing_option_id="fixed-cpm", fixed_price=Decimal("3.25"))


class PackageToPlaceFactory(factory.Factory):
    class Meta:
        model = PackageToPlace[NoProductConfig]

    package_id = factory.Sequence(lambda n: f"pkg-{n}")
    product_id = "product-a"
    name = "Banner"
    delivery_type = "guaranteed"
    product_config = factory.LazyFunction(NoProductConfig)
    pricing = factory.SubFactory(PackagePricingFactory)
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


class GAMCreativePlaceholderFactory(factory.Factory):
    class Meta:
        model = CreativePlaceholder

    width = 300
    height = 250


class GAMProductConfigFactory(factory.Factory):
    """Native product inputs, with actual configured inventory."""

    class Meta:
        model = GAMProductConfig

    targeted_ad_unit_ids = factory.LazyFunction(lambda: ["12345"])
    creative_placeholders = factory.LazyFunction(lambda: [GAMCreativePlaceholderFactory.build()])


class GAMPackageToPlaceFactory(PackageToPlaceFactory):
    class Meta:
        model = PackageToPlace[GAMProductConfig]

    product_config = factory.SubFactory(GAMProductConfigFactory)
    formats_to_provide = factory.LazyAttribute(
        lambda o: (
            package_format_snapshot(
                {"format_kind": "image", "params": {"width": 300, "height": 250}}, product_id=o.product_id
            ),
        )
    )


class GAMBuyToPlaceFactory(BuyToPlaceFactory):
    class Meta:
        model = BuyToPlace[GAMProductConfig]

    packages = factory.LazyFunction(lambda: (GAMPackageToPlaceFactory.build(),))


class MockConnectionConfigFactory(factory.Factory):
    class Meta:
        model = MockConnectionConfig


class Html5BundleRepresentationFactory(factory.Factory):
    class Meta:
        model = Html5BundleRepresentation

    url = "https://cdn.example/ad.zip"


class TrafficSizeFactory(factory.Factory):
    class Meta:
        model = TrafficSize

    width = 300
    height = 250


class FlightChangeFactory(factory.Factory):
    class Meta:
        model = Flight

    start_time = "asap"
    end_time = datetime(2098, 1, 1, tzinfo=UTC)


class MediaRepresentationFactory(factory.Factory):
    class Meta:
        model = MediaRepresentation

    asset_type = "image"
    url = "https://cdn.example/asset"


class AssignmentToTrafficFactory(factory.Factory):
    class Meta:
        model = AssignmentToTraffic

    package_id = "package-a"
    creative = factory.SubFactory(CreativeToTrafficFactory)


class ReportingPeriodFactory(factory.Factory):
    class Meta:
        model = ReportingPeriod

    start = datetime(2030, 1, 1, tzinfo=UTC)
    end = datetime(2030, 1, 4, tzinfo=UTC)


class MediaBuyDeliveryInputsFactory(factory.Factory):
    class Meta:
        model = MediaBuyDeliveryInputs

    currency = "USD"
    package_line_item_ids = ()
    simulated_response = None
