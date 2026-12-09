"""GAM's product reads must preserve its caller's PostgreSQL transaction.

This is an internal repository/adapter contract: a wire request cannot hold
an attached row and an uncommitted revision lock across an adapter method.
Only the external GAM client is replaced, using the existing SOAP harness.
"""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import object_session

from src.adapters.base import AdapterCreateRequest
from src.core.database.models import MediaBuy, SyncJob, WorkflowStep
from src.core.database.repositories.uow import MediaBuyUoW, SyncJobUoW, WorkflowUoW
from src.core.format_resolver import get_format
from src.core.helpers.adapter_helpers import get_adapter
from src.core.operator_errors import GAMNotConnected
from src.core.security.outbound_http import CounterpartyUrl
from src.core.tenant_context import TenantContext
from src.core.tools._adapter_booking import record_adapter_booking_requirements
from src.services.order_approval_service import start_order_approval_background
from tests.factories import (
    GAMInventoryFactory,
    MediaBuyFactory,
    PrincipalFactory,
    ProductFactory,
    ProductInventoryMappingFactory,
    TenantFactory,
)
from tests.factories.adapter import AdapterPackageFactory
from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory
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
        env.get_session().commit()
        identity = PrincipalFactory.make_identity(
            principal_id=principal.principal_id,
            tenant_id=tenant.tenant_id,
            tenant=TenantContext.from_orm_model(tenant),
            platform_mappings=principal.platform_mappings,
        )
        adapter = get_adapter(identity)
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


def _booking_values(product_id, format_ids, delivery_type, operation):
    """The conformant request, package and creative shared by booking contracts."""
    start = datetime.now(UTC) + timedelta(days=1)
    end = start + timedelta(days=7)
    request = AdapterCreateRequest.from_buyer_request(
        CreateMediaBuyRequestFactory.build(
            packages=[PackageRequestFactory.build(product_id=product_id)], start_time=start, end_time=end
        )
    )
    if operation.endswith("approved-create"):
        request = request.model_copy(update={"already_approved": True})
        assert request.already_approved is True
    package = AdapterPackageFactory.build(
        package_id="booking-package",
        name="Booking package",
        product_id=product_id,
        delivery_type=delivery_type,
        cpm=5.0,
        impressions=10000,
        format_ids=format_ids,
    )
    creatives = {package.package_id: [gam_tag_asset("booking-creative", size=(300, 250))["creative"]]}
    pricing = {package.package_id: {"pricing_model": "cpm", "rate": 5.0, "currency": "USD", "is_fixed": True}}
    return request, package, start, end, pricing, creatives


def _record_pending_requirements(unit, session, env, identity, result, request, package, media_buy_id, slack_origin):
    """Tentative seller rows exist on the owner's connection; effects have not escaped."""
    assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
    assert env.query(SyncJob, tenant_id=identity.tenant_id, sync_type="order_approval") == []
    record_adapter_booking_requirements(
        unit,
        result=result,
        media_buy_id=media_buy_id,
        identity=identity,
        webhook_url=str(request.push_notification_config.url) if request.push_notification_config else None,
        packages=[package],
    )
    # Builders stage rows deliberately. Flush this held caller transaction
    # before querying it; no commit/close or different session is involved.
    session.flush()
    step_id = job_id = None
    if result.requires_activation_approval:
        workflows = unit.join(WorkflowUoW).workflows
        assert workflows is not None
        [step] = [step for step in workflows.get_all_steps() if step.tool_name == "activate_gam_order"]
        step_id = step.step_id
        assert step.status == "approval"
        assert step.request_data["order_id"] == result.media_buy_id
        assert step.context.tenant_id == identity.tenant_id
        assert step.context.principal_id == identity.principal.principal_id
        [mapping] = workflows.get_mappings_for_step(step_id)
        assert (mapping.object_type, mapping.object_id, mapping.action) == ("media_buy", media_buy_id, "activate")
    if result.requires_order_approval_polling:
        jobs = unit.join(SyncJobUoW).sync_jobs
        assert jobs is not None
        job = jobs.find_running("order_approval", order_id=result.media_buy_id)
        assert job is not None
        job_id = job.sync_id
        assert job.progress["media_buy_id"] == media_buy_id
        assert not any(thread.name == f"approval-{job_id}" for thread in threading.enumerate())
    assert env.query(WorkflowStep, tool_name="activate_gam_order") == []
    assert env.query(SyncJob, tenant_id=identity.tenant_id, sync_type="order_approval") == []
    if slack_origin is not None:
        assert slack_origin.hits == 0
    return step_id, job_id


def _assert_released_requirements(env, tenant_id, step_id, job_id, slack_origin, *, committed):
    steps = env.query(WorkflowStep, tool_name="activate_gam_order")
    assert [step.step_id for step in steps] == ([step_id] if committed and step_id else [])
    jobs = finish_order_approval_workers(env, tenant_id, cancel=False)
    assert [job.sync_id for job in jobs] == ([job_id] if committed and job_id else [])
    if committed and job_id:
        assert jobs[0].status == "completed"
    if slack_origin is not None:
        assert slack_origin.hits == int(committed and step_id is not None)
        if committed:
            assert slack_origin.last_request.json()["attachments"][0]["fields"][0]["value"] == step_id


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
    request, package, start, end, pricing, creatives = _booking_values(product_id, format_ids, delivery_type, operation)
    if operation.endswith("approved-create"):
        assert adapter._requires_manual_approval("create_media_buy") is True
    original = env.get_one(MediaBuy, media_buy_id=media_buy_id).name
    sentinel = "Uncommitted booking sentinel"

    with MediaBuyUoW(tenant_id, dry_run=rollback) as unit:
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
        inputs = unit.products.legacy_booking_inputs([product_id])
        assert inputs[product_id].implementation_config["targeted_ad_unit_ids"] == ["4000002"]
        assert inputs[product_id].implementation_config["targeted_placement_ids"] == ["5000001"]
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
                implementation_config={} if operation == "resolve-empty" else inputs[product_id].implementation_config,
                provenance=CounterpartyUrl(field="packages[0].format_ids[0].agent_url"),
            )
        else:
            method = adapter.validate_media_buy_request if operation == "validate" else adapter.create_media_buy
            if operation != "validate":
                assert (
                    adapter.validate_media_buy_request(
                        request, [package], start, end, pricing, creatives_by_package=creatives, product_inputs=inputs
                    )
                    == []
                )
            result = method(
                request, [package], start, end, pricing, creatives_by_package=creatives, product_inputs=inputs
            )

        step_id = job_id = None
        if operation != "validate" and not operation.startswith("resolve-"):
            assert result.requires_activation_approval is operation.startswith("guaranteed-")
            assert result.requires_order_approval_polling is ("deferred-" in operation)
            step_id, job_id = _record_pending_requirements(
                unit, session, env, identity, result, request, package, media_buy_id, slack_origin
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
            assert result == []
        else:
            assert result.media_buy_id
            [call] = adapter.client_manager.get_service("LineItemService").createLineItems.call_args_list
            [line_item] = call.args[0]
            inventory = line_item["targeting"]["inventoryTargeting"]
            assert inventory["targetedAdUnits"] == [{"adUnitId": "4000002", "includeDescendants": True}]
            assert inventory["targetedPlacements"] == [{"placementId": "5000001"}]
            assert line_item["creativePlaceholders"][0]["size"] == {"width": 300, "height": 250}

    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == (original if rollback else sentinel)
    _assert_released_requirements(env, tenant_id, step_id, job_id, slack_origin, committed=not rollback)


def test_booking_snapshot_omits_missing_products_and_keeps_unresolved_mapping_config(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        product = ProductFactory(
            tenant=tenant,
            implementation_config={"targeted_ad_unit_ids": ["configured"], "nested": {"value": "original"}},
        )
        ProductInventoryMappingFactory(product=product, inventory_id="unresolved")
        foreign = TenantFactory()
        ProductFactory(tenant=foreign, product_id="foreign-product")
        GAMInventoryFactory(tenant=foreign, inventory_id="unresolved")
        with MediaBuyUoW(tenant.tenant_id) as unit:
            assert unit.products is not None
            inputs = unit.products.legacy_booking_inputs([product.product_id, "missing-product", "foreign-product"])
            assert set(inputs) == {product.product_id}
            config = inputs[product.product_id].implementation_config
            assert config["targeted_ad_unit_ids"] == ["configured"]
            config["nested"]["value"] = "snapshot edit"
            stored = unit.products.get_by_id(product.product_id)
            assert stored is not None
            assert stored.implementation_config["nested"]["value"] == "original"
        env.get_session().expire_all()


@pytest.mark.parametrize(
    ("booking_env", "operation"), [(False, "guaranteed-deferred-create")], indirect=["booking_env"]
)
def test_combined_booking_requirements_are_discarded_when_owner_raises(booking_env, operation):
    env, tenant_id, product_id, media_buy_id, adapter, formats, delivery_type, identity, slack_origin = booking_env
    request, package, start, end, pricing, creatives = _booking_values(product_id, formats, delivery_type, operation)
    original = env.get_one(MediaBuy, media_buy_id=media_buy_id).name
    step_id = job_id = None
    with pytest.raises(RuntimeError, match="seller write failed"):
        with MediaBuyUoW(tenant_id) as unit:
            assert unit.media_buys is not None and unit.products is not None
            buy = unit.media_buys.update_fields(media_buy_id, name="Must roll back")
            assert buy is not None
            session = object_session(buy)
            assert session is not None
            result = adapter.create_media_buy(
                request,
                [package],
                start,
                end,
                pricing,
                creatives_by_package=creatives,
                product_inputs=unit.products.legacy_booking_inputs([product_id]),
            )
            assert result.requires_activation_approval and result.requires_order_approval_polling
            step_id, job_id = _record_pending_requirements(
                unit, session, env, identity, result, request, package, media_buy_id, slack_origin
            )
            raise RuntimeError("seller write failed")
    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == original
    _assert_released_requirements(env, tenant_id, step_id, job_id, slack_origin, committed=False)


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
            assert job.error_message == GAMNotConnected.MESSAGE
        assert len(set(ids)) == 2
        assert {job.sync_id for job in env.query(SyncJob)} == set(ids)
