"""A product may be booked repeatedly. Each package owns its own state."""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.models import MediaPackage
from tests.harness.media_buy_create import MediaBuyCreateEnv


@pytest.mark.requires_db
@pytest.mark.parametrize("countries", [("US", "CA"), ("CA", "GB", "US")])
def test_package_state_is_keyed_by_package_id(integration_db, countries):
    with MediaBuyCreateEnv() as env:
        _, _, product, option = env.setup_media_buy_data()
        start = datetime.now(UTC) + timedelta(days=3)
        requested = [
            {
                "product_id": product.product_id,
                "pricing_option_id": option.pricing_option_id,
                "targeting_overlay": {"geo_countries": [country]},
                "budget": 1000 * index,
            }
            for index, country in enumerate(countries, 1)
        ]
        result = env.call_impl(
            brand={"domain": "example.com"},
            packages=requested,
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        packages = env.query(MediaPackage, media_buy_id=result.media_buy_id)
        saved = {package.package_id: package.package_config for package in packages}
        assert len(saved) == len(requested)
        for sent, received in zip(requested, result.packages, strict=True):
            stored = saved[received.package_id]
            assert stored["product_id"] == sent["product_id"]
            assert stored["budget"]["total"] == sent["budget"]
            assert stored["targeting_overlay"]["geo_countries"] == sent["targeting_overlay"]["geo_countries"]
