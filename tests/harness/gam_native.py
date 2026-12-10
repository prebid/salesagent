"""Native GAM contract environments; the sole replacement is Google's SOAP SDK."""

from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.google_ad_manager import GoogleAdManager
from tests.factories import PrincipalFactory
from tests.harness._base import IntegrationEnv
from tests.helpers.gam_client import stub_gam_client


class NativeAdapterEnv(IntegrationEnv):
    def buy_for_product(
        self, product, *, targeting_overlay=None, config_class=None, pricing_model="cpm", currency="USD"
    ):
        from datetime import UTC, datetime, timedelta
        from decimal import Decimal

        from src.adapters.gam_implementation_config_schema import GAMProductConfig
        from src.core.adapter_types import BuyToPlace, PackagePricing, PackageToPlace
        from src.core.product_conversion import convert_pricing_option_to_adcp
        from tests.factories import PricingOptionFactory

        config_class = config_class or GAMProductConfig
        pricing = PricingOptionFactory(product=product, pricing_model=pricing_model, currency=currency)
        budget = Decimal("5") if pricing_model == "flat_rate" else Decimal("50")
        start = datetime.now(UTC) + timedelta(days=1)
        return BuyToPlace(
            media_buy_id="native-buy",
            connection_id="conn",
            advertiser_id="123",
            currency=currency,
            total_budget=budget,
            start_time=start,
            end_time=start + timedelta(days=7),
            packages=(
                PackageToPlace(
                    package_id="pkg_001",
                    product_id=product.product_id,
                    name="Package 1",
                    delivery_type=product.delivery_type,
                    product_config=config_class.model_validate(product.implementation_config),
                    pricing=PackagePricing(option=convert_pricing_option_to_adcp(pricing)),
                    budget=budget,
                    unit_cost=Decimal("5"),
                    volume=1 if pricing_model == "flat_rate" else 10000,
                    targeting_overlay=targeting_overlay,
                ),
            ),
        )


class NativeGamEnv(NativeAdapterEnv):
    EXTERNAL_PATCHES = {
        "gam_client": "src.adapters.gam.client.ad_manager.AdManagerClient",
    }

    def arrange(self, *, custom_targeting_values=None, secondary_currencies=()):
        self.client = stub_gam_client(
            custom_targeting_values=custom_targeting_values, secondary_currencies=secondary_currencies
        )
        self.mock["gam_client"].return_value = self.client
        principal = PrincipalFactory.make_identity(platform_mappings={"google_ad_manager": {"advertiser_id": "123"}})
        self.adapter = GoogleAdManager(
            {"refresh_token": "external-test-refresh-token"},
            principal.principal,
            network_code="123456",
            advertiser_id="123",
            trafficker_id="2000001",
            tenant_id=principal.tenant_id,
            targeting_config={},
            tenant_ai_config=principal.tenant.ai_config,
        )
        self.adapter.connection_id = "conn"
        self.adapter._rfc_connection = GAMConnectionConfig(
            network_code="123456",
            trafficker_id="2000001",
            network_time_zone="UTC",
            network_currency_code="USD",
            secondary_currency_codes=tuple(secondary_currencies),
        )

    def display_buy(self, *, size=(300, 250), line_item_type=None, pricing_model="cpm", currency="USD"):
        from tests.factories import ProductFactory, TenantFactory

        config = {"targeted_ad_unit_ids": ["4000001"], "creative_placeholders": [{"width": size[0], "height": size[1]}]}
        if line_item_type is not None:
            config["line_item_type"] = line_item_type
        product = ProductFactory(
            tenant=TenantFactory(),
            implementation_config=config,
            delivery_type="guaranteed" if line_item_type in {"STANDARD", "SPONSORSHIP"} else "non_guaranteed",
        )
        return self.buy_for_product(product, pricing_model=pricing_model, currency=currency)
