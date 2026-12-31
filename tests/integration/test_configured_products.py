"""Discovery and booking use the same scoped, expiring targeting agreement."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from src.core.resolved_identity import identity_of
from src.core.schemas import GetProductsRequest
from src.core.tools.products import _get_products_impl
from tests.harness.media_buy_create import MediaBuyCreateEnv
from tests.harness.transport import Transport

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
        from src.core.database.models import MediaPackage

        stored = env.get_one(MediaPackage, package_id=package.package_id)
        assert stored.catalog_product_id == source.product_id
        assert stored.package_config["product_id"] == offer.product_id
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
@pytest.mark.parametrize("transport", [Transport.REST, Transport.MCP, Transport.A2A])
def test_offer_rechecked_on_booking(integration_db, mutation, code, transport):
    from src.core.database.models import ConfiguredOffer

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
        response = env.call_via(
            transport,
            brand={"domain": "example.com"},
            packages=[{"product_id": product.product_id, "budget": 2000, "pricing_option_id": "cpm_usd_fixed"}],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        response.assert_wire_error(code, recovery="correctable")


def test_age_support_is_bookable_and_forecast_clips_only_modeled_inventory(integration_db):
    with MediaBuyCreateEnv(ad_server="mock") as env:
        _, _, source, _ = env.setup_media_buy_data()
        (supported,) = discover(env, brief="Video", required_overlay_support={"demographics": {"age": True}}).products
        assert supported.product_id != source.product_id and supported.is_custom
        age = {"age": {"min": 18, "max": 120, "include_unknown": False}}
        (bounded,) = discover(env, brief="Video", targeting_overlay={"demographics": age}).products
        assert bounded.forecast.points[0].metrics.impressions.mid > 0
        (base,) = discover(env, brief="Video", targeting_overlay={"geo_countries": None, "demographics": None}).products
        assert base.product_id == source.product_id
        start = datetime.now(UTC) + timedelta(days=1)
        buy = env.call_impl(
            brand={"domain": "example.com"},
            packages=[
                {
                    "product_id": supported.product_id,
                    "pricing_option_id": "cpm_usd_fixed",
                    "budget": 2000,
                    "targeting_overlay": {"demographics": age},
                }
            ],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        assert buy.packages[0].targeting_overlay.demographics.age.max == 120


def test_approval_uses_source_even_after_discovery_offer_has_been_collected(integration_db):
    from src.core.database.models import ConfiguredOffer, MediaPackage

    with MediaBuyCreateEnv(ad_server="mock", human_review_required=True) as env:
        tenant, _, source, _ = env.setup_media_buy_data()
        tenant.human_review_required = True
        env.get_session().commit()
        env.mock["adapter"].return_value.manual_approval_operations = ["create_media_buy"]
        env.mock["adapter"].return_value.manual_approval_required = True
        (offer,) = discover(env, brief="Deliver only in the US").products
        start = datetime.now(UTC) + timedelta(days=1)
        env.call_impl(
            brand={"domain": "example.com"},
            packages=[{"product_id": offer.product_id, "budget": 2000, "pricing_option_id": "cpm_usd_fixed"}],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        (pending,) = env.media_buys_awaiting_approval()
        row = env.get_one(MediaPackage, media_buy_id=pending.media_buy_id)
        assert row.catalog_product_id == source.product_id
        assert row.package_config["product_id"] == offer.product_id
        env.get_session().delete(env.get_one(ConfiguredOffer, offer_id=offer.product_id))
        env.get_session().commit()
        approval = env.approve_pending_media_buy()
        assert approval.ok, approval.error


def test_update_keeps_age_while_replacing_country(integration_db):
    from src.core.database.models import MediaPackage
    from src.core.database.repositories.account_serialization import account_from_row
    from src.core.schemas import UpdateMediaBuyRequest
    from tests.factories.principal import PrincipalFactory
    from tests.harness.media_buy_dual import MediaBuyDualEnv

    with MediaBuyDualEnv(ad_server="mock") as env:
        env.setup_media_buy_data()
        (offer,) = discover(env, brief="Deliver only in the US and only to people ages 18 through 44.").products
        start = datetime.now(UTC) + timedelta(days=1)
        buy = env.call_impl(
            brand={"domain": "example.com"},
            packages=[{"product_id": offer.product_id, "budget": 2000, "pricing_option_id": "cpm_usd_fixed"}],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        package_id = buy.packages[0].package_id
        account = account_from_row(env.setup_default_account())
        env.call_impl(
            identity=PrincipalFactory.make_account_identity(env.identity, account),
            req=UpdateMediaBuyRequest(
                account={"account_id": account.account_id},
                idempotency_key="test-change-country-001",
                media_buy_id=buy.media_buy_id,
                packages=[{"package_id": package_id, "targeting_overlay": {"geo_countries": ["CA"]}}],
            ),
        )
        env.get_session().expire_all()
        stored = env.get_one(MediaPackage, package_id=package_id).package_config["targeting_overlay"]
        assert stored["geo_countries"] == ["CA"]
        assert stored["demographics"]["age"]["max"] == 44


def test_dynamic_guidance_does_not_replace_the_bookable_price(integration_db, monkeypatch):
    def enriched(self, products, **kwargs):
        for product in products:
            product.pricing_options[0] = product.pricing_options[0].model_copy(update={"fixed_price": 999})
        return products

    monkeypatch.setattr(
        "src.services.dynamic_pricing_service.DynamicPricingService.enrich_products_with_pricing", enriched
    )
    with MediaBuyCreateEnv(ad_server="mock") as env:
        _, _, _, option = env.setup_media_buy_data()
        (offer,) = discover(env, brief="Deliver only in the US").products
        assert float(offer.pricing_options[0].fixed_price) == float(option.rate)
        start = datetime.now(UTC) + timedelta(days=1)
        buy = env.call_impl(
            brand={"domain": "example.com"},
            packages=[{"product_id": offer.product_id, "pricing_option_id": "cpm_usd_fixed", "budget": 2000}],
            start_time=start,
            end_time=start + timedelta(days=7),
        )
        assert buy.packages[0].product_id == offer.product_id
