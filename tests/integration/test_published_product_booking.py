"""PostgreSQL publication and booking across distinct seller transactions (RFC #2529)."""

from decimal import Decimal

import pytest

from src.core.database.models import AdapterConfig, MediaBuyPlacement, MediaPackage, TenantAuthConfig
from src.core.database.repositories.product import ProductRepository
from src.core.tools.media_buy_create import ApprovalOutcome
from tests.factories import StoredPlacementFactory
from tests.factories.request import SyncCreativesRequestFactory, fresh_idempotency_key
from tests.harness.client import AdCPTestClient
from tests.harness.transport import Transport
from tests.helpers.media_buy_approval import booking_controller_env

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_catalog_edit_after_acceptance_keeps_the_approved_gam_line_on_its_bought_placement(integration_db):
    with booking_controller_env(auto_create=False, forecast_pending=False) as (env, tenant_id, _, payload):
        products = ProductRepository(env.get_session(), tenant_id)
        product = products.get_by_id("product_0")
        [owner] = product.connection_memberships
        tenant = env.ensure_tenant(auth_setup_mode=False)
        env.get_one(TenantAuthConfig, tenant_id=tenant.tenant_id).oidc_enabled = True
        product.placements = [StoredPlacementFactory(placement_id="homepage", mode="targetable")]

        def publish(placement, rate):
            [price] = product.pricing_options
            price.rate = Decimal(rate)
            products.set_connection_config(
                product,
                owner.connection_id,
                {
                    **owner.config_document,
                    "targeted_placement_ids": [placement],
                    "placement_targeting": [
                        {"placement_id": "homepage", "targeting_name": f"slot-{placement}", "targeting": {}}
                    ],
                },
            )
            env.get_session().commit()

        publish("100", "5.00")
        initial = env.call_via(Transport.REST, **payload)
        assert not initial.is_error, initial.wire_error_envelope
        assert initial.require_wire()["status"] == "submitted"
        publish("200", "8.00")
        connection = env.get_one(AdapterConfig, tenant_id=tenant_id)
        # Both registered spellings resolve the same configured adapter.
        connection.adapter_type = "gam"
        env.get_session().commit()

        approval = env.approve_pending_media_buy()
        assert approval.outcome is ApprovalOutcome.EXECUTED, approval.error
        [line] = env.gam_objects_created("LineItemService", "createLineItems")
        assert list(map(str, line["targeting"]["inventoryTargeting"]["targetedPlacementIds"])) == ["100"]
        assert line["costPerUnit"]["microAmount"] == 5_000_000

        [package] = env.query(MediaPackage)
        assert package.booked_version_id != product.published_version_id
        request = SyncCreativesRequestFactory.payload(account=payload["account"])
        [creative] = request["creatives"]
        creative_id = creative["creative_id"]
        request["assignments"] = [
            {"creative_id": creative_id, "package_id": package.package_id, "placement_ids": ["homepage"]}
        ]
        synced = AdCPTestClient(env).call("sync_creatives", request, Transport.REST)
        assert not synced.is_error, synced.wire_error_envelope
        assert synced.wire_response is not None, synced.error
        [result] = synced.wire_response["creatives"]
        assert result["assigned_to"] == [package.package_id], result
        env.approve_creative_as_seller(creative_id)
        [association] = env.gam_objects_created(
            "LineItemCreativeAssociationService", "createLineItemCreativeAssociations"
        )
        assert association["targetingName"] == "slot-100"
        assert str(association["lineItemId"]) == str(line["id"])

        next_order = env.call_via(Transport.REST, **(payload | {"idempotency_key": fresh_idempotency_key()}))
        assert next_order.require_wire()["status"] == "submitted"
        next_approval = env.approve_pending_media_buy()
        assert next_approval.outcome is ApprovalOutcome.EXECUTED, next_approval.error
        booked_lines = env.gam_objects_created("LineItemService", "createLineItems")
        assert [
            list(map(str, row["targeting"]["inventoryTargeting"]["targetedPlacementIds"])) for row in booked_lines
        ] == [
            ["100"],
            ["200"],
        ]
        assert [row["costPerUnit"]["microAmount"] for row in booked_lines] == [5_000_000, 8_000_000]


def test_two_package_acceptance_racing_publication_binds_both_products_from_one_catalog(integration_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    with booking_controller_env(auto_create=False, package_count=2, forecast_pending=False) as (
        env,
        tenant,
        _,
        payload,
    ):
        engine = env.get_session().get_bind()
        locking = Event()

        def lock_attempted(_connection, _cursor, statement, _params, _context, _many):
            if "FOR SHARE" in statement and "products" in statement:
                locking.set()

        with ThreadPoolExecutor(max_workers=1) as buyer, Session(engine) as editor:
            event.listen(engine, "before_cursor_execute", lock_attempted)
            try:
                products = ProductRepository(editor, tenant)
                for product_id in ("product_0", "product_1"):
                    product = products.get_by_id(product_id)
                    product.name = f"Second publication of {product_id}"
                editor.flush()
                purchase = buyer.submit(env.call_via, Transport.REST, **payload)
                assert locking.wait(30), "buyer did not reach the catalog while the edit was uncommitted"
                editor.commit()
                accepted = purchase.result(timeout=30)
            finally:
                editor.rollback()
                event.remove(engine, "before_cursor_execute", lock_attempted)
        assert not accepted.is_error, accepted.wire_error_envelope
        assert accepted.require_wire()["status"] == "submitted"
        rows = env.query(MediaPackage)
        assert {package.booked_version.name for package in rows} == {
            "Second publication of product_0",
            "Second publication of product_1",
        }
        replay = env.call_via(Transport.REST, **payload)
        assert replay.require_wire() == accepted.require_wire() | {"replayed": True}
        assert {row.booked_version_id for row in env.query(MediaPackage)} == {row.booked_version_id for row in rows}


def test_review_refuses_a_repurposed_connection_before_any_vendor_write(integration_db):
    with booking_controller_env(auto_create=False, forecast_pending=False) as (env, tenant, _, payload):
        accepted = env.call_via(Transport.REST, **payload)
        assert accepted.require_wire()["status"] == "submitted"
        connection = env.get_one(AdapterConfig, tenant_id=tenant)
        connection.adapter_type = "mock"
        connection.config_json = {}
        env.get_session().commit()

        approval = env.approve_pending_media_buy()
        assert approval.outcome is ApprovalOutcome.FAILED, approval
        assert approval.error is not None
        assert approval.error.field == "product_config"
        assert env.query(MediaBuyPlacement) == []
        assert not env.gam_objects_created("OrderService", "createOrders")
        assert not env.gam_objects_created("LineItemService", "createLineItems")
