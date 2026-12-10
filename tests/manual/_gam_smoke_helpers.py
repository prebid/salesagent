"""Shared implementation of the explicitly configured manual GAM smoke entrypoints."""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any

from pydantic import Field, SecretStr

from src.adapters.gam.client import GAMClientManager, safe_get
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.gam_implementation_config_schema import GAMProductConfig
from src.core.adapter_transaction import vendor_transaction
from src.core.adapter_types import (
    AdServerConnection,
    BuyToPlace,
    Cancel,
    PackagePricing,
    PackageToPlace,
    Pause,
    Placement,
    PlanRefusal,
)
from src.core.helpers.adapter_helpers import get_adapter
from src.core.schemas import Targeting
from src.core.tools._adapter_booking import activate_placements, plan_booking
from src.core.validation_helpers import run_async_in_sync_context
from tests.factories.principal import PrincipalFactory
from tests.factories.product import PricingOptionRequestFactory


class _SmokeConnection(GAMConnectionConfig):
    """The manual CLI receives its execution credential directly from its operator."""

    refresh_token: SecretStr = Field(exclude=True, repr=False)

    def execution_credential(self) -> tuple[str, str]:
        return "refresh_token", self.refresh_token.get_secret_value()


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
        self.created_orders: list[Placement] = []
        self.gam_config = {"network_code": network_code, "refresh_token": refresh_token, "trafficker_id": trafficker_id}

    @cached_property
    def adapter(self):
        identity = PrincipalFactory.make_identity(
            principal_id="gam_smoke_buyer",
            tenant_id="gam_manual_smoke",
            platform_mappings={"google_ad_manager": {"advertiser_id": self.advertiser_id}},
        )
        self.connection_id = f"manual-gam-{self.network_code}"
        network = GAMClientManager(self.gam_config, self.network_code).get_service("NetworkService").getCurrentNetwork()
        connection = AdServerConnection(
            tenant_id=identity.tenant_id,
            connection_id=self.connection_id,
            adapter_key="google_ad_manager",
            config=_SmokeConnection(
                **self.gam_config,
                network_time_zone=network["timeZone"],
                network_currency_code=network["currencyCode"],
                secondary_currency_codes=safe_get(network, "secondaryCurrencyCodes") or [],
            ),
        )
        return get_adapter(identity, connection)

    def book_package(
        self,
        package_id: str,
        *,
        delivery_type: str = "non_guaranteed",
        targeting_overlay: Targeting | None = None,
        budget: float = 1.0,
        cpm: float = 1.0,
    ) -> Placement:
        if not self.ad_unit_id:
            raise ValueError("An explicitly designated test ad unit is required")
        adapter = self.adapter
        start = datetime.now(UTC) + timedelta(hours=1)
        package = PackageToPlace[GAMProductConfig](
            package_id=package_id,
            product_id=package_id,
            name=f"GAM smoke {package_id}",
            delivery_type=delivery_type,
            budget=Decimal(str(budget)),
            unit_cost=Decimal(str(cpm)),
            volume=int(budget / cpm * 1000),
            targeting_overlay=targeting_overlay,
            pricing=PackagePricing(option=PricingOptionRequestFactory.build(fixed_price=cpm)),
            product_config=GAMProductConfig.model_validate(
                {
                    "targeted_ad_unit_ids": [self.ad_unit_id],
                    "creative_placeholders": [{"width": 300, "height": 250}],
                    "line_item_type": "STANDARD" if delivery_type == "guaranteed" else "PRICE_PRIORITY",
                }
            ),
        )
        buy = BuyToPlace[GAMProductConfig](
            media_buy_id=f"gam-smoke-{uuid.uuid4().hex}",
            connection_id=self.connection_id,
            advertiser_id=self.advertiser_id,
            currency="USD",
            total_budget=package.budget,
            start_time=start,
            end_time=start + timedelta(days=1),
            packages=(package,),
        )
        with vendor_transaction():
            placed = adapter.execute(plan_booking(adapter, buy))
            self.created_orders.append(placed)
            assert placed.line_items[package_id], "GAM returned no line-item ID for the booked package"
            run_async_in_sync_context(
                activate_placements([placed], {placed.connection_id: adapter}, wait_for_activation=True)
            )
        return placed

    def test_automatic_activation(self) -> dict[str, Any]:
        placed = self.book_package("non_guaranteed")
        return {"test": "non_guaranteed_booking", "success": True, "order_id": placed.order_id}

    def test_guaranteed_activation_requirement(self) -> dict[str, Any]:
        placed = self.book_package("guaranteed", delivery_type="guaranteed")
        return {"test": "guaranteed_booking", "success": True, "order_id": placed.order_id}

    def _apply(self, placement, change):
        plan = self.adapter.plan_update(placement, (change,))
        if isinstance(plan, PlanRefusal):
            raise ValueError(f"GAM refused {change.kind} on {placement.order_id}: {plan.problems}")
        return self.adapter.execute_update(plan)

    def test_lifecycle_pause_resume(self) -> dict[str, Any]:
        placed = self.book_package("lifecycle")
        for paused in (True, False):
            result = self._apply(placed, Pause(paused=paused))
            assert result.order_id == placed.order_id
        return {"test": "pause_resume", "success": True, "order_id": placed.order_id}

    def cleanup_gam_orders(self) -> bool:
        failed = []
        for placed in self.created_orders:
            try:
                self._apply(placed, Cancel())
            except Exception as exc:
                print(f"Cleanup failed for order {placed.order_id}: {exc}")
                failed.append(placed)
        self.created_orders = failed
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
        result = self.smoke.book_package(
            "custom_keys",
            targeting_overlay=Targeting(custom={"gam": {"key_values": self._custom_values()}}),
            budget=2.0,
            cpm=2.0,
        )
        return result.order_id

    def test_combined_supported(self) -> str:
        result = self.smoke.book_package(
            "geo_custom_keys",
            targeting_overlay=Targeting(
                geo_countries=["US"],
                geo_regions=["US-CA"],
                custom={"gam": {"key_values": self._custom_values(alternate=True)}},
            ),
            budget=3.0,
            cpm=3.0,
        )
        return result.order_id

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
