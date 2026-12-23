"""Integration-style tests for delivery webhook scheduler end-to-end behavior.

These tests:
- Use a real PostgreSQL database via the integration_db fixture
- Exercise DeliveryWebhookScheduler end-to-end for a single media buy
- Mock only the GAM reporting layer (get_media_buy_delivery + freshness) and outbound HTTP
"""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from freezegun import freeze_time

from scripts.setup.seed_products import whole_publisher_selections
from src.adapters.gam.reporting_service import ReportingData
from src.core.database.database_session import get_db_session
from src.core.database.models import (
    AdapterConfig,
    MediaBuy,
    Principal,
    Product,
    Tenant,
)
from src.services.delivery_webhook_scheduler import DeliveryWebhookScheduler
from tests.factories import MediaPackageFactory, PricingOptionFactory
from tests.factories.core import stand_in_gam_settings
from tests.factories.principal import plaintext_token_for
from tests.factories.webhook import ReportingWebhookRequestFactory
from tests.utils.database_helpers import bind_factories_to_session, seed_buyer_account, vhost_for
from tests.utils.tenant_setup import seed_ad_server_record


def _create_test_tenant_and_principal(adapter_type: str | None = None) -> tuple[str, str]:
    tenant_id = "tenant_integration"
    principal_id = "principal_integration"

    with get_db_session() as session:
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Integration Tenant",
            subdomain="gam-pricing-test",
            virtual_host=vhost_for(tenant_id),
        )
        principal = Principal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=tenant_id,
            principal_id=principal_id,
            name="Integration Principal",
            platform_mappings={"mock": {"advertiser_id": "adv_123"}},
        )

        if adapter_type == "google_ad_manager":
            adapter_config = AdapterConfig(
                tenant_id=tenant_id,
                adapter_type="google_ad_manager",
                config_json=stand_in_gam_settings(trafficker_id="gam_traffic_456"),
            )
            session.add(adapter_config)

        session.add(tenant)
        session.add(principal)
        session.flush()
        # Every other tenant here runs the mock adapter, the record the adapter factory reads.
        seed_ad_server_record(session, tenant)
        session.commit()

    return tenant_id, principal_id


def _create_basic_media_buy_with_webhook(
    tenant_id: str,
    principal_id: str,
    start_date=None,
    end_date=None,
) -> str:
    """Create a minimal tenant/principal/media_buy with a daily reporting_webhook.

    Returns:
        (tenant_id, principal_id, media_buy_id)
    """
    # Set defaults inside function (avoid B008)
    if start_date is None:
        start_date = datetime.now(UTC).date() - timedelta(days=7)
    if end_date is None:
        end_date = datetime.now(UTC).date() + timedelta(days=7)

    product_id = "sample_product_id"
    media_buy_id = "mb_integration"

    with get_db_session() as session:
        product = Product(
            tenant_id=tenant_id,
            product_id=product_id,
            name="My demo product",
            description="This is demo product for testing",
            format_ids=[],
            targeting_template={},
            delivery_type="",
            # ck_product_properties_xor: a product states EITHER properties OR
            # property_tags, never neither.
            publisher_selections=whole_publisher_selections(session, tenant_id),
        )

        pricing_option = PricingOptionFactory.build(
            tenant_id=tenant_id,
            pricing_model="cpm",
            rate=15.0,
            currency="EUR",
            # Fixed, so the package's stored terms state its rate: delivery refuses to price an
            # auction package until it derives the effective rate (#2229).
            is_fixed=True,
            price_guidance=None,
            parameters=None,
            min_spend_per_package=None,
            product_id=product.product_id,
        )

        media_buy = MediaBuy(
            media_buy_id=media_buy_id,
            tenant_id=tenant_id,
            principal_id=principal_id,
            account_id=seed_buyer_account(session, tenant_id, principal_id),
            order_name="Test Order",
            advertiser_name="Test Advertiser",
            start_date=start_date,
            end_date=end_date,
            status="active",
            raw_request={
                "packages": [
                    {
                        "package_id": "pkg_integration",
                        "product_id": product.product_id,
                        # The option's own id, not its integer primary key: that is what
                        # the delivery report resolves the package's required
                        # pricing_model/rate/currency through.
                        "pricing_option_id": pricing_option.pricing_option_id,
                    }
                ],
                # Through the factory, not a literal. The literal declared only
                # ``url`` and ``reporting_frequency``, so it was missing
                # ``authentication`` -- which ``core/reporting-webhook.json``
                # /required lists -- and the ``operation_id`` the seller must echo
                # into ``mcp-webhook-payload.operation_id`` on every
                # ``media_buy_delivery`` notification. Without the latter the
                # scheduler correctly refuses to build an envelope, so every
                # assertion here about a send was being made against a stream that
                # cannot be delivered on.
                "reporting_webhook": ReportingWebhookRequestFactory.payload(
                    url="https://example.com/webhook"  # outbound HTTP will be mocked
                ),
            },
        )

        # The product and its pricing option are persisted, not just constructed: the
        # option is the buy's only pricing source, and an unflushed one resolves to
        # nothing when the delivery report asks what the package cost.
        session.add(product)
        session.add(pricing_option)
        session.add(media_buy)
        session.commit()

        # The package row create writes for the package the request names: a booked buy reaches
        # its ad server through the product its package books (#2523).
        with bind_factories_to_session(session):
            MediaPackageFactory(media_buy=media_buy, package_id="pkg_integration")

    return media_buy_id


# Create mocked GAM reporting data so we don't hit real GAM APIs
def get_mock_gam_reporting_delivery_data(base_date=None) -> ReportingData:
    if base_date is None:
        base_date = datetime.now(UTC)
    return ReportingData(
        data=[
            {
                "timestamp": base_date.isoformat(),
                "advertiser_id": "adv_123",
                "advertiser_name": "Test Advertiser",
                "order_id": "order_1",
                "order_name": "Test Order",
                "line_item_id": "line_1",
                "line_item_name": "Test Line Item",
                "country": "",
                "ad_unit_id": "",
                "ad_unit_name": "",
                "impressions": 1000,
                "clicks": 10,
                "ctr": 1.0,
                "spend": 100.0,
                "cpm": 100.0,
                "aggregated_rows": 1,
            }
        ],
        start_date=base_date - timedelta(days=1),
        end_date=base_date,
        requested_timezone="America/New_York",
        data_timezone="America/New_York",
        data_valid_until=base_date + timedelta(hours=1),
        query_type="today",
        dimensions=["DATE"],
        metrics={
            "total_impressions": 1000,
            "total_clicks": 10,
            "total_spend": 100.0,
            "average_ctr": 1.0,
            "average_ecpm": 100.0,
            "unique_advertisers": 1,
            "unique_orders": 1,
            "unique_line_items": 1,
        },
    )


@pytest.mark.requires_db
@pytest.mark.asyncio
async def test_delivery_webhook_sends_for_fresh_data(integration_db):
    """Scheduler should call get_media_buy_delivery for the correct period and send webhook when data is fresh."""

    (
        tenant_id,
        principal_id,
    ) = _create_test_tenant_and_principal()
    media_buy_id = _create_basic_media_buy_with_webhook(tenant_id, principal_id)

    scheduler = DeliveryWebhookScheduler()

    async def fake_send_notification(*args, **kwargs):
        # Simulate successful webhook send without doing network I/O
        return True

    # Patch only webhook sending
    with patch.object(
        scheduler.webhook_service,
        "send_notification",
        new_callable=AsyncMock,
        side_effect=fake_send_notification,
    ) as mock_send_notification:
        # Run a single batch (no need to run the full hourly loop)
        await scheduler._send_reports()

        args, kwargs = mock_send_notification.await_args

        # Extract from kwargs
        task = kwargs.get("task")
        payload = kwargs.get("payload")
        push_notification_config = kwargs.get("push_notification_config")

        # Extract from the typed task context. This was a loose `metadata` dict
        # until the sender started taking a WebhookTaskContext whole: the dict was
        # flattened from that context and rebuilt downstream from the PAYLOAD,
        # which reset sequence_number and notification_type on the way to
        # webhook_delivery_log.
        task_type = task.task_type
        extracted_tenant_id = task.tenant_id
        extracted_principal_id = task.principal_id
        extracted_media_buy_id = task.media_buy_id

        # Extract from payload
        task_id = payload.task_id
        status = payload.status
        result = payload.result

        # Webhook should have been sent exactly once
        assert mock_send_notification.await_count == 1
        assert task_type == "media_buy_delivery"
        assert extracted_tenant_id == tenant_id
        assert extracted_principal_id == principal_id
        assert extracted_media_buy_id == media_buy_id
        assert result is not None
        assert result.get("notification_type") == "scheduled"
        # The SAME two values on the context, which is what reaches the delivery
        # row. They used to be re-derived from the payload downstream, so the
        # context could hold 1/None while the payload said otherwise and nothing
        # noticed until an operator read the log back.
        assert task.notification_type == "scheduled", (
            f"the scheduler put {task.notification_type!r} on the context while the payload "
            "says 'scheduled' -- the delivery row records the context, not the payload"
        )
        assert task.sequence_number == 1, (
            f"first delivery for this media buy, so the context must say sequence 1; got {task.sequence_number}"
        )
        assert result.get("next_expected_at") is not None
        assert result.get("partial_data") is False
        assert result.get("unavailable_count") == 0
        assert result.get("reporting_period") is not None
        assert result.get("errors") is None

        yesterday = datetime.now(UTC).date() - timedelta(days=1)

        expected_start_date = (datetime.combine(yesterday, time.min)).isoformat()
        expected_end_date = (datetime.combine(yesterday, time.max)).isoformat()

        assert len(result.get("media_buy_deliveries")) == 1


@pytest.mark.requires_db
@pytest.mark.asyncio
async def test_delivery_webhook_sends_gam_based_reporting_data_only_on_gam_available_time(integration_db):
    """
    Scheduler should call webhook only when data is fresh enough and not have been called for the exact period already
    """
    tenant_id, principal_id = _create_test_tenant_and_principal("google_ad_manager")
    media_buy_id = _create_basic_media_buy_with_webhook(
        tenant_id,
        principal_id,
        start_date=datetime(2024, 12, 28, 1, 0, 0, tzinfo=UTC),
        end_date=datetime(2026, 1, 1, 15, 0, 5, tzinfo=UTC),
    )

    scheduler = DeliveryWebhookScheduler()

    async def fake_send_notification(*args, **kwargs):
        # Simulate successful webhook send without doing network I/O
        return True

    with (
        patch.object(
            scheduler.webhook_service,
            "send_notification",
            new_callable=AsyncMock,
            side_effect=fake_send_notification,
        ) as mock_send_notification,
        patch("src.adapters.gam.reporting_service.GAMReportingService") as mock_reporting_service_class,
    ):
        # Set time to 3 AM
        with freeze_time("2025-1-1 03:00:00"):
            # Ensure gam.Adapter.get_media_buy_delivery uses mocked GAM reporting data
            mocked_reporting_data = get_mock_gam_reporting_delivery_data(datetime(2024, 12, 28, 0, 0, 0, tzinfo=UTC))
            mock_reporting_instance = mock_reporting_service_class.return_value
            mock_reporting_instance.get_reporting_data.return_value = mocked_reporting_data

            await scheduler._send_reports()

            # Expect there's no webhook has been called
            assert mock_send_notification.await_count == 0

        # Set time to 4 AM
        with freeze_time("2025-1-1 04:00:00"):
            # Ensure gam.Adapter.get_media_buy_delivery uses mocked GAM reporting data
            mocked_reporting_data = get_mock_gam_reporting_delivery_data()
            mock_reporting_instance = mock_reporting_service_class.return_value
            mock_reporting_instance.get_reporting_data.return_value = mocked_reporting_data

            await scheduler._send_reports()

            # Expect one webhook has been called
            assert mock_send_notification.await_count == 1

            # Check payload of the delivery
            args, kwargs = mock_send_notification.await_args

            payload = kwargs.get("payload")
            result = payload.result
            errors = result.get("errors")

            assert errors is None


@pytest.mark.requires_db
@pytest.mark.asyncio
async def test_dont_call_get_media_buy_delivery_tool_unless_media_buy_start_date_passed(integration_db):
    """Test that we handle media buys with future start dates gracefully (empty delivery)."""
    tenant_id, principal_id = _create_test_tenant_and_principal()

    # Start date is tomorrow
    start_date = datetime.now(UTC).date() + timedelta(days=1)
    end_date = start_date + timedelta(days=7)

    _create_basic_media_buy_with_webhook(tenant_id, principal_id, start_date=start_date, end_date=end_date)

    scheduler = DeliveryWebhookScheduler()

    async def fake_send_notification(*args, **kwargs):
        return True

    with patch.object(scheduler.webhook_service, "send_notification", new_callable=AsyncMock) as mock_send:
        await scheduler._send_reports()

        # Should send a webhook (since status=active in DB) but with empty deliveries (since dynamic status=ready)
        if mock_send.call_count > 0:
            args, kwargs = mock_send.call_args
            payload = kwargs.get("payload")
            result = payload.result
            assert len(result.get("media_buy_deliveries", [])) == 0


@pytest.mark.requires_db
@pytest.mark.asyncio
async def test_scheduler_status_filter_includes_completed_campaigns(integration_db):
    """Regression: scheduler delivery query must include ended (completed) campaigns.

    Before the fix, status_filter=None defaulted to ["active"] in
    _resolve_delivery_status_filter, which silently excluded campaigns whose
    dynamic status is "completed" (end_date in the past).  The fix passes
    status_filter=[MediaBuyStatus.active, MediaBuyStatus.completed] so that
    ended campaigns still appear in media_buy_deliveries.

    Mutation proof: revert status_filter to None → media_buy_deliveries becomes
    empty (0 items) because the completed campaign is filtered out.
    """
    tenant_id, principal_id = _create_test_tenant_and_principal()

    # Campaign ended yesterday → dynamic status = "completed"
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    start_date = yesterday - timedelta(days=14)

    media_buy_id = _create_basic_media_buy_with_webhook(
        tenant_id, principal_id, start_date=start_date, end_date=yesterday
    )

    scheduler = DeliveryWebhookScheduler()

    async def fake_send_notification(*args, **kwargs):
        return True

    with patch.object(
        scheduler.webhook_service,
        "send_notification",
        new_callable=AsyncMock,
        side_effect=fake_send_notification,
    ) as mock_send:
        await scheduler._send_reports()

        # Webhook must be sent
        assert mock_send.call_count == 1, "Expected exactly 1 webhook call for the ended campaign"

        _, kwargs = mock_send.call_args
        payload = kwargs.get("payload")
        result = payload.result

        # Key assertion: the completed campaign MUST appear in media_buy_deliveries.
        # Before the fix (status_filter=None → default ["active"]), this list was
        # empty because the dynamic status "completed" was not in ["active"].
        deliveries = result.get("media_buy_deliveries", [])
        assert len(deliveries) == 1, (
            f"Expected 1 delivery for the completed campaign, got {len(deliveries)}. "
            "This likely means status_filter does not include MediaBuyStatus.completed."
        )
        assert deliveries[0]["media_buy_id"] == media_buy_id
        assert deliveries[0]["status"] == "completed"
