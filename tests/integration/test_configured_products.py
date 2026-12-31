"""Discovery and booking use the same scoped, expiring targeting agreement."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from src.core.resolved_identity import identity_of
from src.core.schemas import GetProductsRequest
from src.core.tools.products import _get_products_impl
from tests.harness.media_buy_create import MediaBuyCreateEnv

pytestmark = pytest.mark.requires_db


def discover(env, **kwargs):
    identity = identity_of(env.tenant_id, env.principal_id, env.setup_default_account().account_id)
    request = GetProductsRequest(brand={"domain": "example.com"}, **kwargs)
    return asyncio.run(_get_products_impl(request, identity))


def test_confirm_hard_brief_and_book_implicit_targets(integration_db):
    with MediaBuyCreateEnv(ad_server="mock") as env:
        _, _, source, _ = env.setup_media_buy_data()
        result = discover(env, brief="Deliver only in the US and only to people ages 18 through 44.")
        target = result.targeting_resolution.brief_targeting
        assert target.geo_countries == ["US"]
        assert (target.demographics.age.min, target.demographics.age.max) == (18, 44)
        (offer,) = result.products
        assert offer.product_id != source.product_id and offer.is_custom
        assert offer.expires_at > datetime.now(UTC)
        assert offer.forecast.points[0].metrics.impressions.mid > 0
        start = datetime.now(UTC) + timedelta(days=1)
        result = env.call_impl(
            brand={"domain": "example.com"},
            packages=[{"product_id": offer.product_id, "budget": 2000, "pricing_option_id": "cpm_usd_fixed"}],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        (package,) = result.packages
        assert package.product_id == offer.product_id
        assert package.targeting_overlay.geo_countries == ["US"]
        assert package.targeting_overlay.demographics.age.max == 44
        assert [p.product_id for p in discover(env, brief="Video").products] == [source.product_id]


def test_structured_targeting_and_required_support(integration_db):
    with MediaBuyCreateEnv(ad_server="mock") as env:
        env.setup_media_buy_data()
        result = discover(
            env,
            brief="Video",
            targeting_overlay={"geo_countries": ["US"]},
            required_overlay_support={"geo_countries": True},
        )
        assert result.targeting_resolution is None
        (product,) = result.products
        assert product.is_custom and product.expires_at and product.forecast
        assert product.overlay_support.geo_countries
        assert (
            discover(env, brief="Video", required_overlay_support={"geo_proximity": {"travel_time": True}}).products
            == []
        )


@pytest.mark.parametrize(
    "mutation,code",
    [("expired", "PRODUCT_EXPIRED"), ("another_principal", "PRODUCT_NOT_FOUND"), ("prices", "PRODUCT_UNAVAILABLE")],
)
def test_offer_rechecked_on_booking(integration_db, mutation, code):
    from src.core.database.models import ConfiguredOffer
    from src.core.exceptions import AdcpFailure

    with MediaBuyCreateEnv(ad_server="mock") as env:
        env.setup_media_buy_data()
        (product,) = discover(env, brief="Deliver only in the US").products
        row = env.get_one(ConfiguredOffer, offer_id=product.product_id)
        if mutation == "expired":
            row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        elif mutation == "prices":
            row.prices = []
        else:
            row.principal_id = "another_buyer"
        env.get_session().commit()
        start = datetime.now(UTC) + timedelta(days=1)
        with pytest.raises(AdcpFailure) as error:
            env.call_impl(
                brand={"domain": "example.com"},
                packages=[{"product_id": product.product_id, "budget": 2000, "pricing_option_id": "cpm_usd_fixed"}],
                start_time=start,
                end_time=start + timedelta(days=7),
            )
        assert error.value.response.adcp_error.code == code
