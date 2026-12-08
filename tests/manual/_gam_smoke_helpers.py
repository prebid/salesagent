"""Shared implementation of the explicitly configured manual GAM smoke entrypoints."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any

from src.adapters.base import AdapterCreateRequest, AdapterCreateResult
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.adapter_product import LegacyProductInputs
from src.core.schemas import MediaPackage, Principal, Targeting, TargetingInput
from src.core.stored_package import StoredPackage
from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory


class GAMAutomationTester:
    """Current adapter smoke, retaining the existing manual entrypoint."""

    def __init__(
        self,
        network_code: str,
        advertiser_id: str,
        trafficker_id: str,
        refresh_token: str,
        *,
        ad_unit_id: str | None = None,
    ):
        self.network_code = network_code
        self.advertiser_id = advertiser_id
        self.trafficker_id = trafficker_id
        self.ad_unit_id = ad_unit_id
        self.created_orders: list[str] = []
        self.gam_config = {"network_code": network_code, "refresh_token": refresh_token, "trafficker_id": trafficker_id}

    @cached_property
    def adapter(self) -> GoogleAdManager:
        principal = Principal(
            principal_id="gam_smoke_buyer",
            name="GAM manual smoke",
            platform_mappings={"google_ad_manager": {"advertiser_id": self.advertiser_id}},
        )
        return GoogleAdManager(
            config=self.gam_config,
            principal=principal,
            network_code=self.network_code,
            advertiser_id=self.advertiser_id,
            trafficker_id=self.trafficker_id,
            tenant_id="gam_manual_smoke",
            targeting_config={
                "axe_include_key": None,
                "axe_exclude_key": None,
                "axe_macro_key": None,
                "custom_targeting_keys": {},
            },
            tenant_ai_config=None,
        )

    def book_package(
        self,
        package_id: str,
        *,
        delivery_type: str = "non_guaranteed",
        targeting_overlay: Targeting | None = None,
        budget: float = 1.0,
        cpm: float = 1.0,
    ) -> tuple[AdapterCreateResult, StoredPackage]:
        """Book one in-memory product, with the same current inputs for both scripts."""
        if not self.ad_unit_id:
            raise ValueError("An explicitly designated test ad unit is required")
        start = datetime.now(UTC) + timedelta(hours=1)
        end = start + timedelta(days=1)
        requested = PackageRequestFactory.build(
            product_id=package_id,
            budget=budget,
            targeting_overlay=(
                TargetingInput.model_validate(targeting_overlay, from_attributes=True)
                if targeting_overlay is not None
                else None
            ),
        )
        buyer_request = CreateMediaBuyRequestFactory.build(
            po_number=f"GAM-SMOKE-{package_id}-{start.timestamp()}",
            packages=[requested],
            start_time=start,
            end_time=end,
        )
        package = MediaPackage(
            package_id=package_id,
            product_id=package_id,
            name=f"GAM smoke {package_id}",
            delivery_type=delivery_type,
            impressions=int(budget / cpm * 1000),
            cpm=cpm,
            format_ids=[],
            targeting_overlay=targeting_overlay,
        )
        inputs = LegacyProductInputs(
            package_id,
            delivery_type,
            {
                "targeted_ad_unit_ids": [self.ad_unit_id],
                "creative_placeholders": [{"width": 300, "height": 250}],
                "line_item_type": "STANDARD" if delivery_type == "guaranteed" else "PRICE_PRIORITY",
            },
        )
        result = self.adapter.create_media_buy(
            AdapterCreateRequest.from_buyer_request(buyer_request),
            [package],
            start,
            end,
            package_pricing_info={
                package_id: {
                    "pricing_model": "cpm",
                    "rate": cpm,
                    "currency": "USD",
                    "is_fixed": True,
                    "bid_price": None,
                }
            },
            product_inputs={package_id: inputs},
        )
        # Register a returned order before inspecting its package mapping, so cleanup
        # still owns it if that mapping is incomplete.
        self.created_orders.append(result.media_buy_id)
        stored = StoredPackage(
            package_id=package_id,
            platform_line_item_id=result.platform_line_item_ids.get(package_id),
            pricing_model="cpm",
            currency="USD",
            paused=False,
            product_id=package_id,
            budget=budget,
        )
        assert [p.package_id for p in result.packages] == [package_id]
        assert stored.platform_line_item_id, "GAM returned no line-item ID for the booked package"
        return result, stored

    def test_automatic_activation(self) -> dict[str, Any]:
        """Book a non-guaranteed package; approval/polling facts are not a wire status."""
        result, _ = self.book_package("non_guaranteed")
        assert not result.requires_activation_approval
        return {
            "test": "non_guaranteed_booking",
            "success": True,
            "order_id": result.media_buy_id,
            "requires_order_approval_polling": result.requires_order_approval_polling,
        }

    def test_guaranteed_activation_requirement(self) -> dict[str, Any]:
        """The adapter reports a requirement; the core owns its workflow rows."""
        result, _ = self.book_package("guaranteed", delivery_type="guaranteed")
        assert result.requires_activation_approval
        return {"test": "guaranteed_activation_requirement", "success": True, "order_id": result.media_buy_id}

    def test_lifecycle_pause_resume(self) -> dict[str, Any]:
        result, package = self.book_package("lifecycle")
        for paused in (True, False):
            updated = self.adapter.update_media_buy(
                result.media_buy_id,
                "pause_media_buy" if paused else "resume_media_buy",
                None,
                None,
                datetime.now(UTC),
                packages=[package],
            )
            assert updated.media_buy_id == result.media_buy_id
            assert [(p.package_id, p.paused) for p in updated.affected_packages] == [(package.package_id, paused)]
            package = replace(package, paused=paused)
        return {"test": "pause_resume", "success": True, "order_id": result.media_buy_id}

    def cleanup_gam_orders(self) -> bool:
        """Archive only returned orders; a failed cleanup is a failed smoke run."""
        failed = []
        for order_id in self.created_orders:
            try:
                if not self.adapter.archive_order(order_id):
                    failed.append(order_id)
            except Exception as exc:
                print(f"Cleanup failed for order {order_id}: {exc}")
                failed.append(order_id)
        self.created_orders = failed
        if failed:
            print(f"Archive these test orders manually: {failed}")
        return not failed

    def run_all_tests(self) -> list[dict[str, Any]]:
        results = []
        try:
            for test in (
                self.test_automatic_activation,
                self.test_guaranteed_activation_requirement,
                self.test_lifecycle_pause_resume,
            ):
                try:
                    results.append(test())
                except Exception as exc:
                    results.append({"test": test.__name__, "success": False, "error": str(exc)})
        finally:
            results.append({"test": "archive_cleanup", "success": self.cleanup_gam_orders()})
        return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Book only explicitly designated GAM test resources")
    parser.add_argument("--network-code", required=True)
    parser.add_argument("--advertiser-id", required=True)
    parser.add_argument("--trafficker-id", required=True)
    parser.add_argument("--ad-unit-id", required=True)
    parser.add_argument("--refresh-token", help="OAuth token, or set GAM_TEST_REFRESH_TOKEN")
    args = parser.parse_args()
    refresh_token = args.refresh_token or os.getenv("GAM_TEST_REFRESH_TOKEN")
    if not refresh_token:
        parser.error("--refresh-token or GAM_TEST_REFRESH_TOKEN is required")
    tester = GAMAutomationTester(
        args.network_code, args.advertiser_id, args.trafficker_id, refresh_token, ad_unit_id=args.ad_unit_id
    )
    results = tester.run_all_tests()
    for result in results:
        print(result)
    sys.exit(0 if all(result["success"] for result in results) else 1)


class SupportedTargetingTester:
    """The remaining custom-key inspection cases have no established live replacement."""

    def __init__(self, config_path: Path | None = None):
        path = config_path or Path(__file__).resolve().parents[2] / ".gam-test-config.json"
        with path.open(encoding="utf-8") as source:
            self.test_config = json.load(source)
        self.network_code = self.test_config["test_network"]["network_code"]
        self.smoke = GAMAutomationTester(
            self.network_code,
            self.test_config["test_advertisers"]["primary_test_advertiser"],
            self.test_config["test_users"]["trafficker_id"],
            self.test_config["credentials"]["refresh_token"],
            ad_unit_id=self.test_config["test_ad_units"]["root_ad_unit_id"],
        )

    def _custom_values(self, *, alternate: bool = False) -> dict[str, str]:
        """Use explicit key IDs and existing value names, never the human labels as IDs."""
        configured = self.test_config.get("custom_targeting_keys", {})
        if not configured:
            raise ValueError("Explicit custom targeting key IDs and example_values are required")
        values = {}
        for label, key in configured.items():
            key_id = str(key.get("key_id", ""))
            examples = key.get("example_values", [])
            if not key_id.isdecimal() or not isinstance(examples, list) or not examples:
                raise ValueError(f"Custom key {label!r} requires a numeric key_id and existing example_values")
            key_id = str(int(key_id))
            if key_id in values:
                raise ValueError(f"Duplicate custom targeting key ID {key_id}")
            values[key_id] = str(examples[1] if alternate and len(examples) > 1 else examples[0])
        return values

    def test_key_value_targeting(self) -> str:
        result, _ = self.smoke.book_package(
            "custom_keys",
            targeting_overlay=Targeting(custom={"gam": {"key_values": self._custom_values()}}),
            budget=2.0,
            cpm=2.0,
        )
        return result.media_buy_id

    def test_combined_supported(self) -> str:
        result, _ = self.smoke.book_package(
            "geo_custom_keys",
            targeting_overlay=Targeting(
                geo_countries=["US"],
                geo_regions=["US-CA"],
                custom={"gam": {"key_values": self._custom_values(alternate=True)}},
            ),
            budget=3.0,
            cpm=3.0,
        )
        return result.media_buy_id

    def run_all_tests(self) -> bool:
        passed = True
        try:
            for test in (self.test_key_value_targeting, self.test_combined_supported):
                try:
                    order_id = test()
                    print(
                        f"Booked {test.__name__}: https://admanager.google.com/{self.network_code}#delivery/OrderDetail/orderId={order_id}"
                    )
                except Exception as exc:
                    print(f"FAILED {test.__name__}: {exc}")
                    passed = False
            print(f"Inspect these configured keys/value names: {self.test_config.get('custom_targeting_keys', {})}")
            print(
                "Inspect custom keys alone and with US/California targeting in GAM. Booking success is not fidelity proof."
            )
        finally:
            cleaned = self.smoke.cleanup_gam_orders()
        return passed and cleaned


def targeting_main() -> None:
    sys.exit(0 if SupportedTargetingTester().run_all_tests() else 1)
