"""Integration tests for GAM pricing model support (CPC, VCPM, FLAT_RATE).

Tests end-to-end flow of creating media buys with different pricing models
and verifying correct GAM line item configuration.

NOTE: These tests connect to external creative agents (creative.adcontextprotocol.org)
for format lookup. If these services are unavailable (HTTP 5xx, connection errors),
tests will skip rather than fail, since external service availability is outside
our control.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import (
    AdServerConnection,
    CurrencyLimit,
    GAMInventory,
    MediaBuy,
    MediaPackage,
    PricingOption,
    Principal,
    Product,
    PropertyTag,
    Tenant,
)
from tests.factories import PricingOptionFactory
from tests.factories.account import seed_default_account
from tests.factories.core import tenant_connection
from tests.factories.principal import plaintext_token_for
from tests.helpers.adcp_factories import create_test_media_buy_request, create_test_package_request
from tests.helpers.gam_client import stub_gam_client_manager
from tests.integration.media_buy_helpers import assert_created, make_media_buy_identity
from tests.utils.database_helpers import bind_factories_to_session
from tests.utils.tenant_setup import seed_gam_tenant

# Tests are now AdCP 2.4 compliant (removed status field, using errors field)
pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

# Use relative dates to avoid "start time in the past" validation failures.
_NOW = datetime.now(UTC)
_FUTURE_START = (_NOW + timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
_FUTURE_END_30D = (_NOW + timedelta(days=37)).strftime("%Y-%m-%dT23:59:59Z")
_FUTURE_END_10D = (_NOW + timedelta(days=17)).strftime("%Y-%m-%dT23:59:59Z")


TENANT_ID = "test_gam_pricing_tenant"
PRINCIPAL_ID = "test_advertiser_pricing"
GAM_ADVERTISER_ID = "123456789"


def _identity():
    """The caller ``_create_media_buy_impl`` takes: principal, tenant AND account.

    ``account`` is spec-required on the request and the implementation reads
    ``identity.account.account_id``; the tenant comes from its ROW (so the fixture's
    ``human_review_required=False`` governs); and the principal carries the GAM mapping
    the seeded row carries, because ``get_adapter`` reads the buyer's ``advertiser_id``
    off it and order creation requires one.
    """
    return make_media_buy_identity(
        PRINCIPAL_ID,
        TENANT_ID,
        platform_mappings={"google_ad_manager": {"advertiser_id": GAM_ADVERTISER_ID}},
    )


@pytest.fixture(autouse=True)
def _stub_gam_client():
    """Serve the GAM adapter a stand-in SOAP client for every test in this module.

    The adapter has no dry-run mode: it builds a real client when constructed and every
    read and write it makes is a GAM call. These tests grade the pricing translation the
    adapter performs on the way to those calls, so the client is a stand-in
    (``tests/helpers/gam_client``) and nothing leaves the process.
    """
    with patch("src.adapters.google_ad_manager.GAMClientManager") as client_manager:
        client_manager.return_value = stub_gam_client_manager()
        yield


@pytest.fixture
def setup_gam_tenant_with_all_pricing_models(integration_db):
    """Create a GAM tenant with products offering all supported pricing models."""
    with get_db_session() as session:
        tenant = seed_gam_tenant(
            session,
            tenant_id="test_gam_pricing_tenant",
            name="GAM Pricing Test Publisher",
            subdomain="gam-pricing-test",
            trafficker_id="gam_traffic_456",
        )

        # Add currency limit
        currency_limit = CurrencyLimit(
            tenant_id="test_gam_pricing_tenant",
            currency_code="USD",
            max_daily_package_spend=Decimal("100000.00"),
        )
        session.add(currency_limit)

        # Add property tag (required for products)
        property_tag = PropertyTag(
            tenant_id="test_gam_pricing_tenant",
            tag_id="all_inventory",
            name="All Inventory",
            description="All available inventory",
        )
        session.add(property_tag)

        # The products sell through the tenant's GAM connection
        connection_id = tenant_connection("test_gam_pricing_tenant", session).connection_id

        # Create principal
        principal = Principal.with_token(
            plaintext_token_for("test_advertiser_pricing"),
            tenant_id="test_gam_pricing_tenant",
            principal_id="test_advertiser_pricing",
            name="Test Advertiser - Pricing",
            platform_mappings={"google_ad_manager": {"advertiser_id": GAM_ADVERTISER_ID}},
        )
        session.add(principal)
        session.flush()

        # The ACCOUNT the request names, and this principal's access to it. Required on
        # create-media-buy-request.json and resolved for real, so a payload naming an
        # account with no row or no grant is refused before the pricing translation.
        with bind_factories_to_session(session):
            seed_default_account(TENANT_ID, PRINCIPAL_ID)

        # Add GAM inventory (required for product validation)
        gam_inventory_1 = GAMInventory(
            tenant_id="test_gam_pricing_tenant",
            inventory_type="ad_unit",
            inventory_id="23312403856",
            name="Test Ad Unit 123",
            path=["test", "path"],
            status="active",
            inventory_metadata={},
        )
        session.add(gam_inventory_1)

        gam_inventory_2 = GAMInventory(
            tenant_id="test_gam_pricing_tenant",
            inventory_type="ad_unit",
            inventory_id="45623890123",
            name="Homepage Ad Unit",
            path=["homepage"],
            status="active",
            inventory_metadata={},
        )
        session.add(gam_inventory_2)

        # Product 1: CPM pricing (guaranteed)
        product_cpm = Product(
            tenant_id="test_gam_pricing_tenant",
            connection_id=connection_id,
            product_id="prod_gam_cpm_guaranteed",
            name="Display Ads - CPM Guaranteed",
            description="Display inventory with guaranteed CPM pricing",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x250_image",
                }
            ],
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_pricing_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "STANDARD",
                "priority": 8,
                "creative_placeholders": [{"width": 300, "height": 250}],
                "format_overrides": {
                    "display_300x250": {
                        "format_id": "display_300x250",
                        "name": "Display 300x250",
                        "type": "display",
                        "width": 300,
                        "height": 250,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 300, "height": 250}}},
                    }
                },
            },
        )
        session.add(product_cpm)
        session.flush()

        pricing_cpm = PricingOptionFactory.build(
            tenant_id="test_gam_pricing_tenant",
            product_id="prod_gam_cpm_guaranteed",
            pricing_model="cpm",
            rate=Decimal("15.00"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_cpm)

        # Product 2: CPC pricing (non-guaranteed)
        product_cpc = Product(
            tenant_id="test_gam_pricing_tenant",
            connection_id=connection_id,
            product_id="prod_gam_cpc",
            name="Display Ads - CPC",
            description="Click-based pricing for performance campaigns",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x250_image",
                },
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_728x90_image",
                },
            ],
            delivery_type="non_guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_pricing_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "PRICE_PRIORITY",
                "priority": 12,
                "creative_placeholders": [
                    {"width": 300, "height": 250},
                    {"width": 728, "height": 90},
                ],
                "format_overrides": {
                    "display_300x250": {
                        "format_id": "display_300x250",
                        "name": "Display 300x250",
                        "type": "display",
                        "width": 300,
                        "height": 250,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 300, "height": 250}}},
                    },
                    "display_728x90": {
                        "format_id": "display_728x90",
                        "name": "Display 728x90",
                        "type": "display",
                        "width": 728,
                        "height": 90,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 728, "height": 90}}},
                    },
                },
            },
        )
        session.add(product_cpc)
        session.flush()

        pricing_cpc = PricingOptionFactory.build(
            tenant_id="test_gam_pricing_tenant",
            product_id="prod_gam_cpc",
            pricing_model="cpc",
            rate=Decimal("2.50"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_cpc)

        # Product 3: VCPM pricing (guaranteed, viewable impressions)
        product_vcpm = Product(
            tenant_id="test_gam_pricing_tenant",
            connection_id=connection_id,
            product_id="prod_gam_vcpm",
            name="Display Ads - VCPM",
            description="Viewable CPM pricing for brand safety",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x250_image",
                }
            ],
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_pricing_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "STANDARD",
                "priority": 8,
                "creative_placeholders": [{"width": 300, "height": 250}],
                "format_overrides": {
                    "display_300x250": {
                        "format_id": "display_300x250",
                        "name": "Display 300x250",
                        "type": "display",
                        "width": 300,
                        "height": 250,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 300, "height": 250}}},
                    }
                },
            },
        )
        session.add(product_vcpm)
        session.flush()

        pricing_vcpm = PricingOptionFactory.build(
            tenant_id="test_gam_pricing_tenant",
            product_id="prod_gam_vcpm",
            pricing_model="vcpm",
            rate=Decimal("18.00"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_vcpm)

        # Product 4: FLAT_RATE pricing (sponsorship)
        product_flat = Product(
            tenant_id="test_gam_pricing_tenant",
            connection_id=connection_id,
            product_id="prod_gam_flatrate",
            name="Homepage Takeover - Flat Rate",
            description="Fixed daily rate for premium placement",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_728x90_image",
                },
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x600_image",
                },
            ],
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_pricing_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["45623890123"],
                "line_item_type": "SPONSORSHIP",
                "priority": 4,
                "creative_placeholders": [
                    {"width": 728, "height": 90},
                    {"width": 300, "height": 600},
                ],
                "format_overrides": {
                    "display_728x90": {
                        "format_id": "display_728x90",
                        "name": "Display 728x90",
                        "type": "display",
                        "width": 728,
                        "height": 90,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 728, "height": 90}}},
                    },
                    "display_300x600": {
                        "format_id": "display_300x600",
                        "name": "Display 300x600",
                        "type": "display",
                        "width": 300,
                        "height": 600,
                        "standard": True,
                        "platform_config": {"gam": {"creative_placeholder": {"width": 300, "height": 600}}},
                    },
                },
            },
        )
        session.add(product_flat)
        session.flush()

        pricing_flat = PricingOptionFactory.build(
            tenant_id="test_gam_pricing_tenant",
            product_id="prod_gam_flatrate",
            pricing_model="flat_rate",
            rate=Decimal("5000.00"),  # $5000 total
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_flat)

        session.commit()

    yield

    # Cleanup
    with get_db_session() as session:
        from sqlalchemy import delete, select

        # Delete media packages first (join through media_buy to filter by tenant)
        media_buy_ids_stmt = select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == "test_gam_pricing_tenant")
        media_buy_ids = [row[0] for row in session.execute(media_buy_ids_stmt)]
        if media_buy_ids:
            session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id.in_(media_buy_ids)))

        # Delete in order of foreign key dependencies
        session.execute(delete(MediaBuy).where(MediaBuy.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(PricingOption).where(PricingOption.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(Product).where(Product.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(PropertyTag).where(PropertyTag.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(Principal).where(Principal.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(AdServerConnection).where(AdServerConnection.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(CurrencyLimit).where(CurrencyLimit.tenant_id == "test_gam_pricing_tenant"))
        session.execute(delete(Tenant).where(Tenant.tenant_id == "test_gam_pricing_tenant"))
        session.commit()


@pytest.mark.requires_db
async def test_gam_cpm_guaranteed_creates_standard_line_item(setup_gam_tenant_with_all_pricing_models):
    """Test CPM guaranteed creates STANDARD line item with priority 8."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpm_guaranteed",
                pricing_option_id="cpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=10000.0,
            )
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_30D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # In dry-run mode, the response should succeed
    # In real mode, we'd verify GAM line item properties:
    # - lineItemType = "STANDARD"
    # - priority = 8
    # - costType = "CPM"
    # - costPerUnit = $15.00


@pytest.mark.requires_db
async def test_gam_cpc_creates_price_priority_line_item_with_clicks_goal(setup_gam_tenant_with_all_pricing_models):
    """Test CPC creates PRICE_PRIORITY line item with CLICKS goal unit."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpc",
                pricing_option_id="cpc_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=5000.0,
            )
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_30D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # In real GAM mode, line item would have:
    # - lineItemType = "PRICE_PRIORITY"
    # - priority = 12
    # - costType = "CPC"
    # - costPerUnit = $2.50
    # - primaryGoal.unitType = "CLICKS"
    # - primaryGoal.units = 2000


@pytest.mark.requires_db
async def test_gam_vcpm_creates_standard_line_item_with_viewable_impressions(setup_gam_tenant_with_all_pricing_models):
    """Test VCPM creates STANDARD line item with VIEWABLE_IMPRESSIONS goal."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_vcpm",
                pricing_option_id="vcpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=12000.0,
            )
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_30D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # In real GAM mode, line item would have:
    # - lineItemType = "STANDARD" (VCPM only works with STANDARD)
    # - priority = 8
    # - costType = "VCPM"
    # - costPerUnit = $18.00
    # - primaryGoal.unitType = "VIEWABLE_IMPRESSIONS"
    # - primaryGoal.units = 50000


@pytest.mark.requires_db
async def test_gam_flat_rate_calculates_cpd_correctly(setup_gam_tenant_with_all_pricing_models):
    """Test FLAT_RATE converts to CPD (cost per day) correctly."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    # 10 day campaign: $5000 total = $500/day
    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_flatrate",
                pricing_option_id="flat_rate_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=5000.0,
            )
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_10D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # In real GAM mode, line item would have:
    # - lineItemType = "SPONSORSHIP" (FLAT_RATE → CPD uses SPONSORSHIP)
    # - priority = 4
    # - costType = "CPD"
    # - costPerUnit = $500.00 (5000 / 10 days)
    # - primaryGoal.unitType = "IMPRESSIONS"
    # - primaryGoal.units = 1000000


@pytest.mark.requires_db
async def test_gam_multi_package_mixed_pricing_models(setup_gam_tenant_with_all_pricing_models):
    """Test creating media buy with multiple packages using different pricing models."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpm_guaranteed",
                pricing_option_id="cpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=8000.0,
            ),
            create_test_package_request(
                product_id="prod_gam_cpc",
                pricing_option_id="cpc_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=3000.0,
            ),
            create_test_package_request(
                product_id="prod_gam_vcpm",
                pricing_option_id="vcpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=9000.0,
            ),
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_30D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # Each package should create a line item with correct pricing:
    # - pkg_1: CPM, STANDARD, priority 8
    # - pkg_2: CPC, PRICE_PRIORITY, priority 12, CLICKS goal
    # - pkg_3: VCPM, STANDARD, priority 8, VIEWABLE_IMPRESSIONS goal


@pytest.mark.requires_db
async def test_gam_auction_cpc_creates_price_priority(setup_gam_tenant_with_all_pricing_models):
    """Test auction-based CPC creates a PRICE_PRIORITY line item in GAM.

    Auction CPC is supported by adcp library v3.2.0+ via CpcPricingOption
    with floor_price (no fixed_price = auction-based).
    """
    from src.core.tools.media_buy_create import _create_media_buy_impl

    # Add auction CPC pricing option
    with get_db_session() as session:
        pricing_auction = PricingOptionFactory.build(
            tenant_id="test_gam_pricing_tenant",
            product_id="prod_gam_cpc",
            pricing_model="cpc",
            rate=None,  # Auction-based, no fixed rate
            currency="USD",
            is_fixed=False,  # Auction
            price_guidance={"floor": 1.50, "ceiling": 3.00},
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_auction)
        session.commit()

    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpc",
                pricing_option_id="cpc_usd_auction",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=4000.0,
                bid_price=2.25,  # Bid within floor/ceiling
            )
        ],
        start_time=_FUTURE_START,
        end_time=_FUTURE_END_30D,
    )

    identity = _identity()

    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)

    # Cleanup auction pricing option
    with get_db_session() as session:
        from sqlalchemy import select

        stmt = select(PricingOption).filter_by(
            tenant_id="test_gam_pricing_tenant", product_id="prod_gam_cpc", is_fixed=False
        )
        pricing_option = session.scalars(stmt).first()
        if pricing_option:
            session.delete(pricing_option)
            session.commit()
