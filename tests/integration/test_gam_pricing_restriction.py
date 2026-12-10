"""Integration test for GAM pricing model restrictions (AdCP PR #88).

Tests that GAM adapter properly enforces CPM-only restriction.

NOTE: These tests connect to external creative agents (creative.adcontextprotocol.org)
for format lookup. If these services are unavailable (HTTP 5xx, connection errors),
tests will skip rather than fail, since external service availability is outside
our control.

# --- Test Source-of-Truth Audit ---
# Audited: 2026-03-08
#
# SPEC_BACKED (4/4 tests):
#   test_gam_rejects_cpcv_pricing_model
#     — AdCP spec: INVALID_PRICING_MODEL error code; CPCV not in GAM's
#       PricingCompatibility.ADCP_TO_GAM_COST_TYPE (GAM API: ForecastService.CostType)
#   test_gam_accepts_cpm_pricing_model
#     — AdCP spec: CPM is a defined pricing model; GAM supports CPM natively
#   test_gam_rejects_cpp_from_multi_pricing_product
#     — AdCP spec: INVALID_PRICING_MODEL error code; CPP not in GAM's
#       PricingCompatibility.ADCP_TO_GAM_COST_TYPE
#   test_gam_accepts_cpm_from_multi_pricing_product
#     — AdCP spec: CPM is a defined pricing model; GAM supports CPM natively
# ---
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


TENANT_ID = "test_gam_tenant"
PRINCIPAL_ID = "test_advertiser"
GAM_ADVERTISER_ID = "987654321"


def _identity():
    """The caller ``_create_media_buy_impl`` takes: principal, tenant AND account.

    ``account`` is spec-required on the request and the implementation reads
    ``identity.account.account_id``, so a plain ``ResolvedIdentity`` is the wrong TYPE --
    see ``make_media_buy_identity``, which also loads the tenant from its row.
    """
    # The GAM mapping of the seeded principal ROW: get_adapter reads the buyer's
    # advertiser_id off identity.principal.platform_mappings and passes it to the adapter
    # as company_id, which order creation requires.
    return make_media_buy_identity(
        PRINCIPAL_ID,
        TENANT_ID,
        platform_mappings={"google_ad_manager": {"advertiser_id": GAM_ADVERTISER_ID}},
    )


def _get_future_date_range() -> tuple[str, str]:
    """Get a valid future date range for tests.

    Returns start_time (tomorrow) and end_time (30 days from now) as ISO strings.
    """
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    end_date = tomorrow + timedelta(days=30)
    start_time = tomorrow.strftime("%Y-%m-%dT00:00:00Z")
    end_time = end_date.strftime("%Y-%m-%dT23:59:59Z")
    return start_time, end_time


@pytest.fixture(autouse=True)
def _stub_gam_client():
    """Serve the GAM adapter a stand-in SOAP client for every test in this module.

    The adapter has no dry-run mode: it builds a real client when it is constructed.
    These tests grade the PRICING decision the adapter makes before and around that
    call, so the client is a stand-in (``tests/helpers/gam_client``) and no request
    leaves the process.
    """
    with patch("src.adapters.google_ad_manager.GAMClientManager") as client_manager:
        client_manager.return_value = stub_gam_client_manager()
        yield


@pytest.fixture
def setup_gam_tenant_with_non_cpm_product(integration_db):
    """Create a GAM tenant with a product offering non-CPM pricing."""
    with get_db_session() as session:
        tenant = seed_gam_tenant(
            session,
            tenant_id="test_gam_tenant",
            name="GAM Test Publisher",
            subdomain="gam-test",
            trafficker_id="987654",
        )

        # Add currency limit
        currency_limit = CurrencyLimit(
            tenant_id="test_gam_tenant",
            currency_code="USD",
            max_daily_package_spend=Decimal("50000.00"),
        )
        session.add(currency_limit)

        # Add property tag (required for products)
        property_tag = PropertyTag(
            tenant_id="test_gam_tenant",
            tag_id="all_inventory",
            name="All Inventory",
            description="All available inventory",
        )
        session.add(property_tag)

        # Create principal
        principal = Principal.with_token(
            plaintext_token_for("test_advertiser"),
            tenant_id="test_gam_tenant",
            principal_id="test_advertiser",
            name="Test Advertiser",
            platform_mappings={"google_ad_manager": {"advertiser_id": GAM_ADVERTISER_ID}},
        )
        session.add(principal)
        session.flush()

        # The ACCOUNT the request names, and this principal's access to it. Required on
        # create-media-buy-request.json and resolved for real, so a payload naming an
        # account with no row or no grant is refused before the pricing check under test.
        with bind_factories_to_session(session):
            seed_default_account(TENANT_ID, PRINCIPAL_ID)

        # Add GAM inventory (required for product validation)
        # Note: Using numeric ID as GAM requires numeric ad unit IDs
        gam_inventory = GAMInventory(
            tenant_id="test_gam_tenant",
            inventory_type="ad_unit",
            inventory_id="23312403856",
            name="Test Ad Unit for Pricing Tests",
            path=["test"],
            status="active",
            inventory_metadata={},
        )
        session.add(gam_inventory)

        # Create product with CPCV pricing (not supported by GAM)
        product = Product(
            tenant_id="test_gam_tenant",
            connection_id=tenant_connection("test_gam_tenant", session).connection_id,
            product_id="prod_gam_cpcv",
            name="Video Ads - CPCV",
            description="Video inventory with CPCV pricing",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "video_standard_30s",
                }
            ],
            delivery_type="non_guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "STANDARD",
                "priority": 8,
                "creative_placeholders": [{"width": 300, "height": 250}],
            },
        )
        session.add(product)
        session.flush()

        # Add CPCV pricing option
        pricing_cpcv = PricingOptionFactory.build(
            tenant_id="test_gam_tenant",
            product_id="prod_gam_cpcv",
            pricing_model="cpcv",
            rate=Decimal("0.40"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_cpcv)

        # Create product with CPM pricing (supported by GAM)
        product_cpm = Product(
            tenant_id="test_gam_tenant",
            connection_id=tenant_connection("test_gam_tenant", session).connection_id,
            product_id="prod_gam_cpm",
            name="Display Ads - CPM",
            description="Display inventory with CPM pricing",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x250_image",
                }
            ],
            delivery_type="guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "STANDARD",
                "priority": 8,
                "creative_placeholders": [{"width": 300, "height": 250}],
            },
        )
        session.add(product_cpm)
        session.flush()

        # Add CPM pricing option
        pricing_cpm = PricingOptionFactory.build(
            tenant_id="test_gam_tenant",
            product_id="prod_gam_cpm",
            pricing_model="cpm",
            rate=Decimal("12.50"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_cpm)

        # Create product with multiple pricing models including non-CPM
        product_multi = Product(
            tenant_id="test_gam_tenant",
            connection_id=tenant_connection("test_gam_tenant", session).connection_id,
            product_id="prod_gam_multi",
            name="Premium Package",
            description="Multiple pricing models (some unsupported)",
            format_ids=[
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "display_300x250_image",
                },
                {
                    "agent_url": "https://creative.adcontextprotocol.org",
                    "id": "video_standard_30s",
                },
            ],
            delivery_type="non_guaranteed",
            publisher_selections=whole_publisher_selections(session, "test_gam_tenant"),
            targeting_template={},
            implementation_config={
                "targeted_ad_unit_ids": ["23312403856"],
                "line_item_type": "PRICE_PRIORITY",
                "priority": 12,
                "creative_placeholders": [{"width": 300, "height": 250}],
                "format_overrides": {
                    "video_standard_30s": {
                        "platform_config": {"gam": {"creative_placeholder": {"width": 640, "height": 480}}},
                    }
                },
            },
        )
        session.add(product_multi)
        session.flush()

        # Add CPM (supported)
        pricing_multi_cpm = PricingOptionFactory.build(
            tenant_id="test_gam_tenant",
            product_id="prod_gam_multi",
            pricing_model="cpm",
            rate=Decimal("15.00"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
        )
        session.add(pricing_multi_cpm)

        # Add CPP (not supported by GAM)
        pricing_multi_cpp = PricingOptionFactory.build(
            tenant_id="test_gam_tenant",
            product_id="prod_gam_multi",
            pricing_model="cpp",
            rate=Decimal("250.00"),
            currency="USD",
            is_fixed=True,
            price_guidance=None,
            parameters={"demographic": "A18-49"},
            min_spend_per_package=None,
        )
        session.add(pricing_multi_cpp)

        session.commit()

    yield

    # Cleanup
    with get_db_session() as session:
        from sqlalchemy import delete, select

        # Delete media packages first (join through media_buy to filter by tenant)
        media_buy_ids_stmt = select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == "test_gam_tenant")
        media_buy_ids = [row[0] for row in session.execute(media_buy_ids_stmt)]
        if media_buy_ids:
            session.execute(delete(MediaPackage).where(MediaPackage.media_buy_id.in_(media_buy_ids)))

        # Delete in order of foreign key dependencies
        session.execute(delete(MediaBuy).where(MediaBuy.tenant_id == "test_gam_tenant"))
        session.execute(delete(PricingOption).where(PricingOption.tenant_id == "test_gam_tenant"))
        session.execute(delete(Product).where(Product.tenant_id == "test_gam_tenant"))
        session.execute(delete(PropertyTag).where(PropertyTag.tenant_id == "test_gam_tenant"))
        session.execute(delete(Principal).where(Principal.tenant_id == "test_gam_tenant"))
        session.execute(delete(AdServerConnection).where(AdServerConnection.tenant_id == "test_gam_tenant"))
        session.execute(delete(CurrencyLimit).where(CurrencyLimit.tenant_id == "test_gam_tenant"))
        session.execute(delete(Tenant).where(Tenant.tenant_id == "test_gam_tenant"))
        session.commit()


@pytest.mark.requires_db
async def test_gam_rejects_cpcv_pricing_model(setup_gam_tenant_with_non_cpm_product):
    """Test that GAM adapter rejects CPCV pricing model with clear error."""
    start_time, end_time = _get_future_date_range()
    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpcv",
                pricing_option_id="cpcv_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=10000.0,
            )
        ],
        start_time=start_time,
        end_time=end_time,
    )

    identity = _identity()

    from src.core.exceptions import AdCPValidationError
    from src.core.tools.media_buy_create import _create_media_buy_impl

    # GAM adapter rejects unsupported pricing models — _impl raises AdCPValidationError
    with pytest.raises(AdCPValidationError):
        await _create_media_buy_impl(req=request, identity=identity)


@pytest.mark.requires_db
async def test_gam_accepts_cpm_pricing_model(setup_gam_tenant_with_non_cpm_product):
    """Test that GAM adapter accepts CPM pricing model."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    start_time, end_time = _get_future_date_range()
    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_cpm",
                pricing_option_id="cpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=10000.0,
            )
        ],
        start_time=start_time,
        end_time=end_time,
    )

    identity = _identity()

    # This should succeed
    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)


@pytest.mark.requires_db
async def test_gam_rejects_cpp_from_multi_pricing_product(setup_gam_tenant_with_non_cpm_product):
    """Test that GAM adapter rejects CPP when buyer chooses it from multi-pricing product."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    start_time, end_time = _get_future_date_range()
    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_multi",
                pricing_option_id="cpp_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=15000.0,
            )
        ],
        start_time=start_time,
        end_time=end_time,
    )

    identity = _identity()

    from src.core.exceptions import AdCPValidationError

    # GAM adapter rejects unsupported pricing models — _impl raises AdCPValidationError
    with pytest.raises(AdCPValidationError):
        await _create_media_buy_impl(req=request, identity=identity)


@pytest.mark.requires_db
async def test_gam_accepts_cpm_from_multi_pricing_product(setup_gam_tenant_with_non_cpm_product):
    """Test that GAM adapter accepts CPM when buyer chooses it from multi-pricing product."""
    from src.core.tools.media_buy_create import _create_media_buy_impl

    start_time, end_time = _get_future_date_range()
    request = create_test_media_buy_request(
        packages=[
            create_test_package_request(
                product_id="prod_gam_multi",
                pricing_option_id="cpm_usd_fixed",  # Generated format: {model}_{currency}_{fixed|auction}
                budget=10000.0,
            )
        ],
        start_time=start_time,
        end_time=end_time,
    )

    identity = _identity()

    # This should succeed - buyer chose CPM from multi-option product
    response = await _create_media_buy_impl(req=request, identity=identity)

    assert_created(response)
