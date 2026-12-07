"""Pure projections at the final-to-legacy adapter boundary (RFC #2529 §3)."""

from decimal import Decimal

import pytest

from src.adapters.base import LegacyCreativePlan, LegacyPlan, _legacy_packages, _legacy_pricing_info
from src.core.adapter_types import AssignmentToTraffic, Placement, Plan
from src.core.format_resolver import package_format_snapshot
from src.core.traffic_carrier import CreativeToTraffic, Html5BundleRepresentation
from tests.factories.adapter import BuyToPlaceFactory, PackageToPlaceFactory
from tests.factories.format import FormatIdFactory


def test_legacy_arguments_preserve_order_volume_and_declared_format_references() -> None:
    ref = FormatIdFactory.build()
    second = PackageToPlaceFactory.build(package_id="second", format_ids=(ref,), paused=True)
    first = PackageToPlaceFactory.build(package_id="first")
    buy = BuyToPlaceFactory.build(packages=(second, first))
    packages = _legacy_packages(buy)

    assert [package.package_id for package in packages] == ["second", "first"]
    assert packages[0].format_ids == [ref]
    assert packages[0].impressions == 10000
    assert packages[0].cpm == 3.25
    assert packages[0].budget == 32.5
    assert packages[0].paused is True


def test_legacy_pricing_reads_the_selected_option_and_bid_without_fabricated_defaults() -> None:
    buy = BuyToPlaceFactory.build()
    assert _legacy_pricing_info(buy) == {
        buy.packages[0].package_id: {
            "pricing_model": "cpm",
            "rate": Decimal("3.25"),
            "currency": "USD",
            "is_fixed": True,
            "bid_price": None,
        }
    }


def test_legacy_projection_keeps_canonical_only_snapshot_without_inventing_a_reference() -> None:
    snapshot = package_format_snapshot(
        {"format_kind": "image", "params": {"width": 970, "height": 250}}, product_id="product-a"
    )
    package = PackageToPlaceFactory.build(formats_to_provide=(snapshot,))
    projected = _legacy_packages(BuyToPlaceFactory.build(packages=(package,)))[0]
    assert projected.format_ids == []
    assert projected.formats_to_provide == [snapshot]


@pytest.mark.parametrize("for_creatives", [False, True])
def test_legacy_plan_approval_binds_bundle_bytes_and_upload_intent(for_creatives: bool) -> None:
    def plan(bundle: bytes, requires_upload: bool = True) -> Plan:
        creative = CreativeToTraffic(
            creative_id="creative-a",
            format_kind="html5",
            representation=Html5BundleRepresentation(url="https://cdn.example/bundle.zip", bundle=bundle),
            option_sizes=(),
            option_size_ranges=(),
            requires_upload=requires_upload,
        )
        if for_creatives:
            placed = Placement(
                connection_id="connection-a",
                media_buy_id="seller-buy",
                advertiser_id="test_adv",
                order_id="order-a",
                line_items={"package-a": ("line-a",)},
            )
            return LegacyCreativePlan(
                placed=placed, assignments=(AssignmentToTraffic(package_id="package-a", creative=creative),)
            )
        package = PackageToPlaceFactory.build(package_id="package-a", creatives=(creative,))
        return LegacyPlan(buy=BuyToPlaceFactory.build(packages=(package,)))

    original = plan(b"original")
    assert original.content_hash != plan(b"revised").content_hash
    assert original.content_hash != plan(b"original", requires_upload=False).content_hash
