"""GAM's product reads must preserve its caller's PostgreSQL transaction.

This is an internal repository/adapter contract: a wire request cannot hold
an attached row and an uncommitted revision lock across an adapter method.
Only the external GAM client is replaced, using the existing SOAP harness.
"""

import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from adcp.types.domains.enums.pacing import Pacing
from sqlalchemy.orm import object_session

from src.adapters import decode_connection_config
from src.core.adapter_product import product_config_for
from src.core.adapter_transaction import vendor_transaction
from src.core.adapter_types import BuyToPlace, PackagePricing, Plan
from src.core.database.models import MediaBuy, SyncJob, WorkflowStep
from src.core.database.repositories.product import ProductRepository
from src.core.database.repositories.uow import MediaBuyUoW, SyncJobUoW
from src.core.format_resolver import get_format
from src.core.helpers.adapter_helpers import get_adapter
from src.core.operator_errors import OrderNotFound
from src.core.security.outbound_http import CounterpartyUrl
from src.core.tenant_context import TenantContext
from src.core.tools._adapter_booking import activate_placements, execute_bookings, package_to_place, plan_booking
from src.core.validation_helpers import run_async_in_sync_context
from src.services.order_approval_service import start_order_approval_background
from tests.factories import (
    GAMInventoryFactory,
    MediaBuyFactory,
    MediaPackageFactory,
    PrincipalFactory,
    ProductFactory,
    ProductInventoryMappingFactory,
    TenantFactory,
)
from tests.factories.adapter import AdapterPackageFactory
from tests.factories.product import PricingOptionRequestFactory
from tests.harness._base import BareIntegrationEnv
from tests.harness.gam import GAM_CLIENT_PATCH, GamSellerMixin
from tests.harness.peer_agent import PeerCreativeAgentMixin
from tests.helpers.gam_client import gam_tag_asset
from tests.helpers.media_buy_approval import finish_order_approval_workers
from tests.helpers.tls_material import start_tls_origin
from tests.utils.tenant_setup import onboard_gam

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class BookingEnv(GamSellerMixin, PeerCreativeAgentMixin, BareIntegrationEnv):
    """The independent factory connection and an actual cold creative-agent peer."""

    EXTERNAL_PATCHES = {"gam_client": GAM_CLIENT_PATCH["gam_client"]}

    def _configure_mocks(self):
        self._configure_gam_client()


@pytest.fixture
def booking_env(integration_db, request):
    with BookingEnv() as env:
        tenant = TenantFactory(tenant_id=env.tenant_id)
        operation = request.node.callspec.params["operation"]
        principal = PrincipalFactory(tenant=tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "123"}})
        adapter_config = onboard_gam(tenant, trafficker_id="2000001")
        adapter_config.gam_manual_approval_required = operation.endswith("approved-create")
        delivery_type = "guaranteed" if operation.startswith("guaranteed-") else "non_guaranteed"
        if "deferred-" in operation:
            env._configure_gam_client(order_approval_faults=["ForecastingError.NO_FORECAST_YET"])
        slack_origin = None
        if operation.startswith("guaranteed-"):
            slack_origin = start_tls_origin(env._guard, "activation Slack receiver")
            tenant.slack_webhook_url = slack_origin.base_url
        legacy = request.param
        format_ids = []
        config = {
            "targeted_ad_unit_ids": ["4000001"],
            "targeted_placement_ids": ["5000000"],
            "creative_placeholders": [{"width": 300, "height": 250}],
        }
        if legacy:
            # A unique peer URL is uncached and not the reference-agent shortcut.
            agent_url = env.host_reference_format("display_728x90_image")
            format_ids = [{"agent_url": agent_url, "id": "display_728x90_image"}]
            config["format_overrides"] = {
                "display_728x90_image": {
                    "platform_config": {"gam": {"creative_placeholder": {"width": 300, "height": 250}}}
                }
            }
        product = ProductFactory(
            tenant=tenant,
            delivery_type=delivery_type,
            implementation_config=config,
        )
        for kind, inventory_id in (("ad_unit", "4000002"), ("placement", "5000001")):
            GAMInventoryFactory(tenant=tenant, inventory_type=kind, inventory_id=inventory_id)
            ProductInventoryMappingFactory(product=product, inventory_type=kind, inventory_id=inventory_id)
        foreign = TenantFactory()
        foreign_product = ProductFactory(tenant=foreign, product_id=product.product_id)
        GAMInventoryFactory(tenant=foreign, inventory_id="foreign-only")
        ProductInventoryMappingFactory(product=product, inventory_id="foreign-only")
        ProductInventoryMappingFactory(product=foreign_product, inventory_id="foreign-only")
        buy = MediaBuyFactory(tenant=tenant, principal=principal, name="Original booking sentinel")
        MediaPackageFactory(
            media_buy=buy,
            package_id="booking-package",
            package_config={"product_id": product.product_id, "name": "Booking package"},
        )
        env.get_session().commit()
        identity = PrincipalFactory.make_identity(
            principal_id=principal.principal_id,
            tenant_id=tenant.tenant_id,
            tenant=TenantContext.from_orm_model(tenant),
            platform_mappings=principal.platform_mappings,
        )
        products = ProductRepository(env.get_session(), tenant.tenant_id)
        products.add_connection(product.product_id, adapter_config.connection_id)
        env.get_session().commit()
        with MediaBuyUoW(tenant.tenant_id) as unit:
            connection = unit.connections.get_snapshot(
                adapter_config.connection_id, decode_config=decode_connection_config
            )
        adapter = get_adapter(identity, connection)
        env._guard("owned approval workers", lambda: finish_order_approval_workers(env, tenant.tenant_id, cancel=True))
        yield (
            env,
            tenant.tenant_id,
            product.product_id,
            buy.media_buy_id,
            adapter,
            format_ids,
            delivery_type,
            identity,
            slack_origin,
        )


def _prepared_plan(adapter, media_buy_id, product_id, format_ids, delivery_type, identity, config):
    start = datetime.now(UTC) + timedelta(days=1)
    package = AdapterPackageFactory.build(
        package_id="booking-package",
        product_id=product_id,
        name="Booking package",
        delivery_type=delivery_type,
        cpm=5.0,
        impressions=10000,
        format_ids=format_ids,
    )
    subject = package_to_place(
        package,
        product_id=product_id,
        product_config=config,
        pricing=PackagePricing(option=PricingOptionRequestFactory.build()),
        budget=Decimal(50),
        pacing=Pacing.even,
        creatives=(gam_tag_asset("booking-creative", size=(300, 250)),),
    )
    buy = BuyToPlace(
        media_buy_id=media_buy_id,
        connection_id=adapter.connection_id,
        advertiser_id=identity.principal.get_adapter_id("google_ad_manager"),
        currency="USD",
        total_budget=subject.budget,
        start_time=start,
        end_time=start + timedelta(days=7),
        packages=(subject,),
    )
    return plan_booking(adapter, buy, [package])


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
@pytest.mark.parametrize(
    ("booking_env", "operation"),
    [(legacy, operation) for legacy in (False, True) for operation in ("validate", "create", "approved-create")]
    + [(True, "resolve-empty"), (True, "resolve-override")]
    + [
        (False, operation)
        for operation in (
            "guaranteed-create",
            "guaranteed-approved-create",
            "deferred-create",
            "deferred-approved-create",
            "guaranteed-deferred-create",
        )
    ],
    indirect=["booking_env"],
)
def test_gam_booking_preserves_caller_transaction(booking_env, operation, rollback):
    env, tenant_id, product_id, media_buy_id, adapter, format_ids, delivery_type, identity, slack_origin = booking_env
    original = env.get_one(MediaBuy, media_buy_id=media_buy_id).name
    sentinel = "Uncommitted booking sentinel"

    with vendor_transaction(), MediaBuyUoW(tenant_id, dry_run=rollback) as unit:
        assert unit.media_buys is not None
        unit.media_buys.lock_revision(media_buy_id)
        buy = unit.media_buys.update_fields(media_buy_id, name=sentinel)
        assert buy is not None
        session = object_session(buy)
        assert session is not None
        transaction = session.get_transaction()
        assert transaction is not None
        assert unit.products is not None
        product = unit.products.get_by_id(product_id)
        assert product is not None
        document = unit.products.connection_inputs([product_id])[product_id].documents[adapter.connection_id]
        assert document["targeted_ad_unit_ids"] == ["4000002"]
        assert document["targeted_placement_ids"] == ["5000001"]
        config = product_config_for("google_ad_manager", document)
        # A later edit is not this booking's input. Both actual adapter methods
        # must use the SAME earlier copied config, including its legacy override.
        unit.products.update_fields(
            product_id,
            implementation_config={
                "targeted_ad_unit_ids": ["later-ad-unit"],
                "creative_placeholders": [{"width": 728, "height": 90}],
            },
        )
        if operation.startswith("resolve-"):
            result = get_format(
                format_ids[0]["id"],
                agent_url=format_ids[0]["agent_url"],
                tenant_id=tenant_id,
                product_id=product_id,
                implementation_config={} if operation == "resolve-empty" else document,
                provenance=CounterpartyUrl(field="packages[0].format_ids[0].agent_url"),
            )
        else:
            plan = _prepared_plan(adapter, media_buy_id, product_id, format_ids, delivery_type, identity, config)
            if operation != "validate":
                placements = []
                execute_bookings(
                    unit.placements,
                    {adapter.connection_id: adapter},
                    {adapter.connection_id: plan},
                    placements,
                    identity=identity,
                    media_buy_id=media_buy_id,
                    package_owners={"booking-package": adapter.connection_id},
                )
                result = placements[0]
                run_async_in_sync_context(
                    activate_placements(placements, {adapter.connection_id: adapter}, wait_for_activation=True)
                )
        assert session.get_transaction() is transaction, "GAM ended the caller's transaction"
        assert object_session(buy) is session, "GAM detached the caller's row"
        assert object_session(product) is session, "GAM detached the caller's product"
        env.get_session().expire_all()
        assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == original
        if operation.startswith("resolve-"):
            placeholder = (result.platform_config or {}).get("gam", {}).get("creative_placeholder")
            assert placeholder == (None if operation == "resolve-empty" else {"width": 300, "height": 250})
        elif operation == "validate":
            assert isinstance(plan, Plan)
            assert env.gam_objects_created("OrderService", "createOrders") == []
        else:
            assert result.media_buy_id
            [call] = adapter.client_manager.get_service("LineItemService").createLineItems.call_args_list
            [line_item] = call.args[0]
            inventory = line_item["targeting"]["inventoryTargeting"]
            assert inventory["targetedAdUnits"] == [{"adUnitId": "4000002", "includeDescendants": True}]
            assert inventory["targetedPlacementIds"] == [5000001]
            assert line_item["creativePlaceholders"][0]["size"] == {"width": 300, "height": 250}

    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == (original if rollback else sentinel)
    with MediaBuyUoW(tenant_id) as verification:
        assert bool(verification.placements.list_for_buy(media_buy_id)) == (not rollback and "create" in operation)
    assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
    assert env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval") == []
    if slack_origin:
        assert slack_origin.hits == 0


def test_booking_snapshot_omits_missing_products_and_keeps_unresolved_mapping_config(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        connection = onboard_gam(tenant, trafficker_id="2000001")
        product = ProductFactory(
            tenant=tenant,
            implementation_config={
                "targeted_ad_unit_ids": ["4000001"],
                "creative_placeholders": [{"width": 300, "height": 250}],
            },
        )
        ProductInventoryMappingFactory(product=product, inventory_id="unresolved")
        foreign = TenantFactory()
        ProductFactory(tenant=foreign, product_id="foreign-product")
        GAMInventoryFactory(tenant=foreign, inventory_id="unresolved")
        with MediaBuyUoW(tenant.tenant_id) as unit:
            unit.products.add_connection(product.product_id, connection.connection_id)
            inputs = unit.products.connection_inputs([product.product_id, "missing-product", "foreign-product"])
            assert set(inputs) == {product.product_id}
            document = inputs[product.product_id].documents[connection.connection_id]
            assert document["targeted_ad_unit_ids"] == ["4000001"]
            document["targeted_ad_unit_ids"].append("local-edit")
            assert unit.products.connection_inputs([product.product_id])[product.product_id].documents[
                connection.connection_id
            ]["targeted_ad_unit_ids"] == ["4000001"]


@pytest.mark.parametrize(
    ("booking_env", "operation"), [(False, "guaranteed-deferred-create")], indirect=["booking_env"]
)
def test_combined_booking_requirements_are_discarded_when_owner_raises(booking_env, operation):
    env, tenant_id, product_id, buy_id, adapter, formats, delivery_type, identity, receiver = booking_env
    original = env.get_one(MediaBuy, media_buy_id=buy_id).name
    with pytest.raises(RuntimeError, match="seller write failed"):
        with vendor_transaction(), MediaBuyUoW(tenant_id) as unit:
            unit.media_buys.update_fields(buy_id, name="Must roll back")
            document = unit.products.connection_inputs([product_id])[product_id].documents[adapter.connection_id]
            plan = _prepared_plan(
                adapter, buy_id, product_id, formats, delivery_type, identity, product_config_for("gam", document)
            )
            execute_bookings(
                unit.placements,
                {adapter.connection_id: adapter},
                {adapter.connection_id: plan},
                [],
                identity=identity,
                media_buy_id=buy_id,
                package_owners={"booking-package": adapter.connection_id},
            )
            raise RuntimeError("seller write failed")
    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=buy_id).name == original
    assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
    assert env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval") == []
    assert receiver.hits == 0
    [order] = env.gam_objects_created("OrderService", "createOrders")
    assert order["isArchived"] is True


def test_two_tenants_can_record_same_order_in_same_second(integration_db, monkeypatch):
    """The scoped duplicate check must not collide on the globally unique job id."""
    import src.services.order_approval_service as approval_service

    class FrozenApprovalClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, 12, tzinfo=UTC)

    monkeypatch.setattr(approval_service, "datetime", FrozenApprovalClock)
    with BareIntegrationEnv() as env:
        tenants = [TenantFactory(), TenantFactory()]
        ids = []
        for tenant in tenants:
            with SyncJobUoW(tenant.tenant_id) as unit:
                assert unit.sync_jobs is not None
                approval_id = start_order_approval_background(
                    unit.sync_jobs, order_id="12345", media_buy_id="mb_123", principal_id="principal_1"
                )
                ids.append(approval_id)
                assert env.query(SyncJob, tenant_id=tenant.tenant_id) == []
                assert not any(thread.name == f"approval-{approval_id}" for thread in threading.enumerate())
            [job] = finish_order_approval_workers(env, tenant.tenant_id, cancel=False)
            # This existing service failure path terminates real workers without
            # requiring a vendor dial; the job creation/release is the subject.
            assert job.status == "failed"
            assert job.error_message == OrderNotFound.MESSAGE
        assert len(set(ids)) == 2
        assert {job.sync_id for job in env.query(SyncJob)} == set(ids)
