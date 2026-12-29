"""Integration tests for targeting validation chain wiring in create_media_buy.

Tests that validate_geo_overlap composes correctly through the real
_create_media_buy_impl call path — Pydantic parsing → model_dump → validation
→ error response. No mocked validators.

Note: removed_dimensions and the pydantic shape check are effectively guarded by the
Pydantic model layer (extra="forbid" rejects unknown fields before validators run).

Covers: (PR review #10).
"""

import uuid
from decimal import Decimal

import pytest

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import Product
from src.core.exceptions import AdCPInvalidRequestError
from src.core.schemas import CreateMediaBuyRequest
from src.core.tools.media_buy_create import _create_media_buy_impl
from tests.factories import PricingOptionFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID, seed_default_account
from tests.helpers.adcp_factories import create_test_package_request
from tests.integration.media_buy_helpers import make_media_buy_identity
from tests.utils.database_helpers import bind_factories_to_session, future_iso_date_range, seed_targeting_test_tenant

pytestmark = pytest.mark.requires_db

TENANT_ID = "test_targeting_validation"
PRINCIPAL_ID = "test_adv"


@pytest.fixture
def targeting_identity(integration_db):
    """Create minimal tenant with one product — enough to reach targeting validation."""
    with get_db_session() as session:
        seed_targeting_test_tenant(
            session,
            tenant_id=TENANT_ID,
            principal_id=PRINCIPAL_ID,
            tenant_name="Targeting Validation Publisher",
            subdomain="targeting-val",
            access_token="test_token",
        )

        product = Product(
            tenant_id=TENANT_ID,
            product_id="prod_display",
            name="Display Ads",
            description="Standard display",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            publisher_selections=whole_publisher_selections(session, TENANT_ID),
        )
        session.add(product)
        session.flush()

        session.add(
            PricingOptionFactory.build(
                tenant_id=TENANT_ID,
                product_id="prod_display",
                pricing_model="cpm",
                rate=Decimal("10.00"),
                currency="USD",
                is_fixed=True,
            )
        )
        with bind_factories_to_session(session):
            seed_default_account(TENANT_ID, PRINCIPAL_ID)
        session.commit()

    return make_media_buy_identity(PRINCIPAL_ID, TENANT_ID)


@pytest.mark.requires_db
async def test_geo_overlap_rejected_through_full_path(targeting_identity):
    """Same country in include and exclude → validation error via real wiring."""
    start, end = future_iso_date_range()
    request = CreateMediaBuyRequest(
        account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
        brand={"domain": "testbrand.com"},
        packages=[
            create_test_package_request(
                product_id="prod_display",
                budget=5000.0,
                pricing_option_id="cpm_usd_fixed",
                targeting_overlay={
                    "geo_countries": ["US"],
                    "geo_countries_exclude": ["US"],
                },
            )
        ],
        start_time=start,
        end_time=end,
        idempotency_key=f"int-key-{uuid.uuid4().hex}",
    )

    with pytest.raises(AdCPInvalidRequestError) as excinfo:
        await _create_media_buy_impl(req=request, identity=targeting_identity)

    assert excinfo.value.details.geo_overlaps == [
        {"include": "geo_countries", "exclude": "geo_countries_exclude", "values": ["US"]}
    ]


@pytest.mark.requires_db
async def test_geo_metro_overlap_rejected_through_full_path(targeting_identity):
    """Same metro DMA in include and exclude → validation error via real wiring."""
    start, end = future_iso_date_range()
    request = CreateMediaBuyRequest(
        account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
        brand={"domain": "testbrand.com"},
        packages=[
            create_test_package_request(
                product_id="prod_display",
                budget=5000.0,
                pricing_option_id="cpm_usd_fixed",
                targeting_overlay={
                    "geo_metros": [{"system": "nielsen_dma", "values": ["501", "803"]}],
                    "geo_metros_exclude": [{"system": "nielsen_dma", "values": ["501"]}],
                },
            )
        ],
        start_time=start,
        end_time=end,
        idempotency_key=f"int-key-{uuid.uuid4().hex}",
    )

    with pytest.raises(AdCPInvalidRequestError) as excinfo:
        await _create_media_buy_impl(req=request, identity=targeting_identity)

    assert excinfo.value.details.geo_overlaps == [
        {"include": "geo_metros", "exclude": "geo_metros_exclude", "system": "nielsen_dma", "values": ["501"]}
    ]
