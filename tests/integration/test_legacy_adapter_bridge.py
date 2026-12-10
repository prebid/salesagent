"""The new internal contract reaches real legacy adapters before core's cutover.

There is no wire caller for this seam yet. Mock's real booking/upload and Kevel's
counterparty calls grade the bridge rather than patching its old methods.
"""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest
from google.auth.credentials import AnonymousCredentials

from src.adapters.base import LegacyAdServerAdapter, LegacyCreativePlan, LegacyPlacement, LegacyPlan, LegacyUpdatePlan
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel, KevelConnectionConfig
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.core.adapter_types import (
    AssignmentToTraffic,
    Budget,
    Flight,
    NoProductConfig,
    Pause,
    PlanRefusal,
    PlatformCreative,
)
from src.core.database.repositories.workflow import WorkflowRepository
from src.core.errors.details import CapabilityRefusalDetails
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPConfigurationError
from src.core.schemas.pricing import FlatRatePricingOption
from src.core.stored_package import StoredPackage
from src.core.traffic_carrier import (
    CreativeToTraffic,
    HtmlRepresentation,
    MediaRepresentation,
    TagUrlRepresentation,
    TrafficSize,
)
from tests.factories import PrincipalFactory, TenantFactory
from tests.factories.account import AccountFactory, AgentAccountAccessFactory
from tests.factories.adapter import BuyToPlaceFactory, CreativeToTrafficFactory, PackageToPlaceFactory
from tests.helpers.gam_client import SoapObject, gam_fault, stub_gam_client

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class _KevelCounterparty:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.creative_id: int | None = 91
        self.flight_id: int = 23
        self.flight_name = "A display name unlike package-a"

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        self.calls.append((method, path, kwargs))
        if method == "POST" and path == "/creative":
            return httpx.Response(200, json={"Id": self.creative_id})
        if method == "POST" and path == "/campaign":
            return httpx.Response(200, json={"Id": 19})
        if method == "POST" and path == "/flight":
            self.flight_name = kwargs["json"]["Name"]
            return httpx.Response(200, json={"Id": self.flight_id})
        return httpx.Response(200, json={"items": [{"Name": self.flight_name, "Id": self.flight_id, "Price": 99.0}]})


class _ConstraintPlugin(LegacyAdServerAdapter[NoProductConfig]):
    """An old adapter extension whose read-only validator raises its classified refusal."""

    adapter_name = "kevel"

    def validate_media_buy_request(self, request, packages, *args, **kwargs):
        raise AdCPCapabilityNotSupportedError(
            field="packages[0].pricing_option_id",
            details=CapabilityRefusalDetails(
                package_id=packages[0].package_id, rejected_value="cpm", accepted_values=["cpc"]
            ),
        )


@pytest.fixture
def kevel_bridge(factory_session):
    tenant = TenantFactory(ad_server="kevel")
    row = PrincipalFactory(tenant=tenant, platform_mappings={"kevel": {"advertiser_id": "7"}})
    principal = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id, principal_id=row.principal_id, platform_mappings=row.platform_mappings
    ).principal
    adapter = Kevel(config={"network_id": "1", "api_key": "test-key"}, principal=principal, tenant_id=tenant.tenant_id)
    vendor = _KevelCounterparty()
    adapter._vendor = vendor
    placement = LegacyPlacement(
        connection_id="connection-a",
        media_buy_id="seller-buy",
        advertiser_id="7",
        order_id="kevel_19",
        line_items={"package-a": ("23",)},
        packages=(
            StoredPackage(
                package_id="package-a",
                platform_line_item_id="23",
                pricing_model="cpm",
                currency="USD",
                paused=False,
                product_id="product-a",
                budget=32.5,
            ),
        ),
    )
    return adapter, placement, vendor


def test_fractional_budget_reaches_the_old_vendor_operation_without_truncation(kevel_bridge) -> None:
    adapter, placement, vendor = kevel_bridge
    plan = adapter.plan_update(placement, [Budget(package_id="package-a", budget=Decimal("32.50"), volume=10000)])
    assert isinstance(plan, LegacyUpdatePlan)
    assert vendor.calls == []
    assert adapter.execute_update(plan) == placement
    # The declared volume is authoritative; a vendor's changed price is not re-read.
    assert vendor.calls == [("PUT", "/flight/23", {"json": {"Impressions": 10000}})]


def test_whole_unsupported_update_refuses_before_the_supported_prefix_writes(kevel_bridge) -> None:
    adapter, placement, vendor = kevel_bridge
    plan = adapter.plan_update(
        placement,
        [
            Pause(package_id="package-a", paused=True),
            Flight(start_time="asap", end_time=datetime(2099, 1, 1, tzinfo=UTC)),
        ],
    )
    assert isinstance(plan, PlanRefusal)
    assert {problem.rejected_value for problem in plan.problems} >= {"flight", "legacy_atomic_update"}
    assert vendor.calls == []


def test_unrepresentable_budget_refuses_instead_of_rounding_before_a_write(kevel_bridge) -> None:
    adapter, placement, vendor = kevel_bridge
    plan = adapter.plan_update(
        placement, [Budget(package_id="package-a", budget=Decimal("32.500000000000000001"), volume=10000)]
    )
    assert isinstance(plan, PlanRefusal)
    assert plan.problems[0].field == "budget"
    assert vendor.calls == []


def test_live_advertiser_mismatch_is_refused_without_retargeting_the_constructed_adapter(kevel_bridge) -> None:
    adapter, _, vendor = kevel_bridge
    plan = adapter.plan(BuyToPlaceFactory.build(advertiser_id="another-advertiser"))
    assert isinstance(plan, LegacyPlan)
    with pytest.raises(AdCPConfigurationError):
        adapter.execute(plan)
    assert adapter.advertiser_id == "7"
    assert vendor.calls == []


@pytest.mark.parametrize("operation", ["create", "update", "creative"])
def test_opaque_sandbox_account_plans_validate_content_but_live_execution_requires_mapping(
    factory_session, operation
) -> None:
    tenant = TenantFactory(ad_server="kevel")
    row = PrincipalFactory(tenant=tenant)
    account = AccountFactory(tenant=tenant, sandbox=True)
    AgentAccountAccessFactory(tenant=tenant, principal=row, account=account)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=row.principal_id,
        platform_mappings=row.platform_mappings,
        ad_server="kevel",
    )
    adapter = Kevel.from_connection_config(KevelConnectionConfig(), identity=identity)
    assert adapter.advertiser_id is None
    package = PackageToPlaceFactory.build(package_id="package-a")
    buy = BuyToPlaceFactory.build(advertiser_id=account.account_id, packages=(package,))
    placed = LegacyPlacement(
        connection_id=buy.connection_id,
        media_buy_id=buy.media_buy_id,
        advertiser_id=account.account_id,
        order_id="19",
        line_items={"package-a": ("23",)},
        packages=(
            StoredPackage(
                package_id="package-a",
                platform_line_item_id="23",
                pricing_model="cpm",
                currency="USD",
                paused=False,
                product_id="product-a",
                budget=32.5,
            ),
        ),
    )
    if operation == "create":
        plan = adapter.plan(buy)
        invalid = adapter.plan(
            buy.model_copy(update={"packages": (PackageToPlaceFactory.build(package_id="package-a", pacing="asap"),)})
        )
        execute = adapter.execute
    elif operation == "update":
        plan = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
        invalid = adapter.plan_update(placed, [Flight(start_time="asap", end_time=buy.end_time)])
        execute = adapter.execute_update
    else:
        creative = CreativeToTrafficFactory.build()
        plan = adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="package-a", creative=creative)])
        invalid = adapter.plan_creatives(
            placed, [AssignmentToTraffic(package_id="package-a", creative=creative, weight=25)]
        )
        execute = adapter.execute_creatives
    assert not isinstance(plan, PlanRefusal)
    assert isinstance(invalid, PlanRefusal)
    assert all(problem.rejected_value != "legacy_advertiser_mismatch" for problem in invalid.problems)
    assert "_vendor" not in adapter.__dict__
    with pytest.raises(AdCPConfigurationError):
        execute(plan)
    assert "_vendor" not in adapter.__dict__


def test_raised_legacy_validator_keeps_declared_rejection_facts(kevel_bridge) -> None:
    adapter, _, _ = kevel_bridge
    plugin = _ConstraintPlugin(config={}, principal=adapter.principal, tenant_id=adapter.tenant_id)
    buy = BuyToPlaceFactory.build(advertiser_id="7")
    plan = plugin.plan(buy)
    assert isinstance(plan, PlanRefusal)
    (problem,) = plan.problems
    assert problem.code == "UNSUPPORTED_FEATURE"
    assert problem.field == "packages[0].pricing_option_id"
    assert problem.package_id == buy.packages[0].package_id
    assert problem.rejected_value == "cpm"
    assert problem.accepted_values == ["cpc"]


@pytest.mark.parametrize("field", ["budget", "unit_cost"])
def test_create_refuses_decimal_projection_loss_before_the_old_creator_runs(kevel_bridge, field) -> None:
    adapter, _, vendor = kevel_bridge
    package = PackageToPlaceFactory.build(**{field: Decimal("32.500000000000000001")})
    plan = adapter.plan(BuyToPlaceFactory.build(advertiser_id="7", packages=(package,)))
    assert isinstance(plan, PlanRefusal)
    assert plan.problems[0].field == field
    assert vendor.calls == []


def test_missing_vendor_creative_id_is_a_typed_assignment_failure(kevel_bridge) -> None:
    adapter, placed, vendor = kevel_bridge
    vendor.creative_id = None
    creative = CreativeToTrafficFactory.build(creative_id="creative-a")
    plan = adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="package-a", creative=creative)])
    assert isinstance(plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(plan)
    assert result.outcome.kind == "failure"
    assert result.outcome.error.error_code is not None


def test_unimplemented_legacy_weight_refuses_before_upload(kevel_bridge) -> None:
    adapter, placed, vendor = kevel_bridge
    creative = CreativeToTrafficFactory.build(creative_id="creative-a")
    plan = adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="package-a", creative=creative, weight=25)])
    assert isinstance(plan, PlanRefusal)
    assert vendor.calls == []


@pytest.mark.parametrize("flight_id", [0, 23])
def test_kevel_creation_update_and_association_keep_actual_flight_id(kevel_bridge, flight_id) -> None:
    adapter, _, vendor = kevel_bridge
    vendor.flight_id = flight_id
    package = PackageToPlaceFactory.build(package_id="package-a", name="A display name unlike package-a")
    buy = BuyToPlaceFactory.build(advertiser_id="7", packages=(package,))
    plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    placed = adapter.execute(plan)
    assert placed.line_items == {"package-a": (str(flight_id),)}
    vendor.calls.clear()
    update = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
    assert isinstance(update, LegacyUpdatePlan)
    adapter.execute_update(update)
    assert vendor.calls == [("PUT", f"/flight/{flight_id}", {"json": {"Impressions": 20000}})]
    vendor.calls.clear()
    creative = CreativeToTrafficFactory.build(
        creative_id="creative-a",
        representation=MediaRepresentation(asset_type="image", url="https://cdn.example/a'b.png"),
        clickthrough_url="https://advertiser.example/a'b",
    )
    creative_plan = adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="package-a", creative=creative)])
    assert isinstance(creative_plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(creative_plan)
    assert result.outcome.kind == "success"
    assert result.outcome.platform_creatives[0].platform_creative_id == "91"
    assert [(method, path) for method, path, _ in vendor.calls] == [("POST", "/creative"), ("POST", "/ad")]
    assert vendor.calls[-1][2]["json"] == {"CreativeId": 91, "FlightId": flight_id, "IsActive": True}
    assert vendor.calls[0][2]["json"]["Body"] == (
        "<a href='https://advertiser.example/a&#x27;b' target='_blank'>"
        "<img src='https://cdn.example/a&#x27;b.png'/></a>"
    )


@pytest.fixture
def gam_bridge(factory_session):
    tenant = TenantFactory(ad_server="google_ad_manager")
    row = PrincipalFactory(tenant=tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "7"}})
    principal = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id, principal_id=row.principal_id, platform_mappings=row.platform_mappings
    ).principal
    size = TrafficSize(width=728, height=90)
    creative = CreativeToTrafficFactory.build(
        creative_id="creative-a",
        format_kind="display_tag",
        representation=TagUrlRepresentation(url="https://ads.example/ad.js"),
        sizes=(size,),
        option_sizes=(size,),
    )
    line_item = SoapObject(
        id=23,
        costPerUnit={"microAmount": 3250000},
        primaryGoal={"units": 10000},
        creativeRotationType="EVEN",
        creativePlaceholders=[SoapObject(size=SoapObject(width=728, height=90), creativeSizeType="PIXEL")],
    )
    client = stub_gam_client(line_items=(line_item,))
    with (
        patch(
            "google.oauth2.service_account.Credentials.from_service_account_info", return_value=AnonymousCredentials()
        ),
        patch("googleads.ad_manager.AdManagerClient", return_value=client),
    ):
        adapter = GoogleAdManager(
            config={"service_account_json": "{}", "manual_approval_required": True},
            principal=principal,
            network_code="123456",
            advertiser_id="7",
            trafficker_id="1",
            tenant_id=tenant.tenant_id,
            tenant_ai_config=None,
        )
        placed = LegacyPlacement(
            connection_id="connection-a",
            media_buy_id="seller-buy",
            advertiser_id="7",
            order_id="19",
            line_items={"package-a": ("23",)},
            packages=(
                StoredPackage(
                    package_id="package-a",
                    platform_line_item_id="23",
                    pricing_model="cpm",
                    currency="USD",
                    paused=False,
                    product_id="product-a",
                    budget=32.5,
                ),
            ),
        )
        yield adapter, placed, client, creative, WorkflowRepository(factory_session, tenant.tenant_id)


def test_core_decided_gam_update_executes_without_second_review_but_old_default_parks(gam_bridge) -> None:
    adapter, placed, client, _, workflows = gam_bridge
    expected = [SoapObject({**client.line_items[0], "primaryGoal": {"units": 20000}})]
    plan = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
    assert isinstance(plan, LegacyUpdatePlan)
    adapter.execute_update(plan)
    service = client.GetService("LineItemService")
    service.updateLineItems.assert_called_once_with(expected)
    assert workflows.list_by_tenant() == []
    adapter.update_media_buy(
        "19", "update_package_budget", "package-a", 97.5, datetime.now(UTC), packages=placed.packages
    )
    assert len(workflows.list_by_tenant()) == 1
    service.updateLineItems.assert_called_once_with(expected)


@pytest.mark.parametrize("final_interface", [False, True], ids=["old-budget-only", "declared-volume"])
def test_gam_budget_refuses_backend_price_drift_only_when_volume_is_declared(gam_bridge, final_interface) -> None:
    adapter, placed, client, _, workflows = gam_bridge
    plan = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
    assert isinstance(plan, LegacyUpdatePlan)
    approved_hash = plan.content_hash
    client.line_items[0]["costPerUnit"] = {"microAmount": 99000000}
    assert plan.content_hash == approved_hash
    service = client.GetService("LineItemService")
    if final_interface:
        with pytest.raises(AdCPConfigurationError) as error:
            adapter.execute_update(plan)
        assert error.value.field == "budget"
        assert client.line_items[0]["primaryGoal"]["units"] == 10000
        service.updateLineItems.assert_not_called()
    else:
        # Unmoved callers supply only budget: retain their existing floored CPM calculation.
        adapter.update_media_buy(
            "19",
            "update_package_budget",
            "package-a",
            65,
            datetime.now(UTC),
            packages=placed.packages,
            already_approved=True,
        )
        assert client.line_items[0]["primaryGoal"]["units"] == 656
        assert len(service.updateLineItems.call_args_list) == 1
    assert workflows.list_by_tenant() == []


def test_flat_rate_budget_edit_refuses_before_identical_vendor_write(gam_bridge) -> None:
    adapter, placed, client, _, workflows = gam_bridge
    option = FlatRatePricingOption(pricing_option_id="fixed-flat", currency="USD", fixed_price=32.5)
    assert option.pricing_model in adapter.get_supported_pricing_models()
    placed = placed.model_copy(
        update={
            "packages": (replace(placed.packages[0], pricing_model=option.pricing_model),),
        }
    )
    client.line_items[0]["costType"] = "CPD"
    client.line_items[0]["primaryGoal"]["units"] = 100
    before_price = dict(client.line_items[0]["costPerUnit"])
    assert placed.packages[0].budget == 32.5
    plan = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=100)])
    assert isinstance(plan, LegacyUpdatePlan)
    with pytest.raises(AdCPCapabilityNotSupportedError) as error:
        adapter.execute_update(plan)
    assert error.value.field == "budget"
    assert error.value.error_code == "UNSUPPORTED_FEATURE"
    assert client.line_items[0]["costPerUnit"] == before_price
    assert client.line_items[0]["primaryGoal"]["units"] == 100
    client.GetService("LineItemService").updateLineItems.assert_not_called()
    assert workflows.list_by_tenant() == []


def _held_gam_association(client, *, weight):
    association = SoapObject(creativeId=91, lineItemId=23, manualCreativeRotationWeight=weight, status="INACTIVE")
    client.created_objects[("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")] = [association]
    return association


@pytest.mark.parametrize(("old_weight", "weight"), [(100, 25), (25, 100)])
def test_reused_gam_creative_applies_weight_and_reactivates_existing_link(gam_bridge, old_weight, weight) -> None:
    adapter, placed, client, creative, _ = gam_bridge
    client.line_items[0]["creativeRotationType"] = "MANUAL"
    held = _held_gam_association(client, weight=old_weight)
    plan = adapter.plan_creatives(
        placed,
        [
            AssignmentToTraffic(
                package_id="package-a",
                creative=creative,
                weight=weight,
                platform_creatives=(PlatformCreative(platform_creative_id="91", outdated=False),),
                serving=True,
            )
        ],
    )
    assert isinstance(plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(plan)
    assert result.outcome.kind == "success"
    assert (held["manualCreativeRotationWeight"], held["status"]) == (weight, "ACTIVE")
    service = client.GetService("CreativeService")
    service.createCreatives.assert_not_called()
    service.updateCreatives.assert_not_called()
    lica = client.GetService("LineItemCreativeAssociationService")
    lica.createLineItemCreativeAssociations.assert_not_called()
    assert len(lica.updateLineItemCreativeAssociations.call_args_list) == 1


def test_fresh_default_weight_is_explicit_when_gam_line_item_is_already_manual(gam_bridge) -> None:
    adapter, placed, client, creative, _ = gam_bridge
    client.line_items[0]["creativeRotationType"] = "MANUAL"
    plan = adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="package-a", creative=creative, weight=100)])
    assert isinstance(plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(plan)
    assert result.outcome.kind == "success"
    (association,) = client.created_objects[
        ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
    ]
    # The pinned SOAP API defaults this omitted field to10, not the carrier's100.
    assert association.get("manualCreativeRotationWeight", 10) == 100


@pytest.mark.parametrize("reuse", [False, True])
def test_gam_rotation_write_failure_is_not_reported_as_success(gam_bridge, reuse) -> None:
    adapter, placed, client, creative, _ = gam_bridge
    client.GetService("LineItemService").updateLineItems.side_effect = gam_fault("ServerError.SERVER_ERROR")
    if reuse:
        _held_gam_association(client, weight=100)
    plan = adapter.plan_creatives(
        placed,
        [
            AssignmentToTraffic(
                package_id="package-a",
                creative=creative,
                weight=25,
                platform_creatives=(PlatformCreative(platform_creative_id="91"),) if reuse else (),
            )
        ],
    )
    assert isinstance(plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(plan)
    assert result.outcome.kind == "failure"
    assert result.outcome.error.error_code is not None
    service = client.GetService("CreativeService")
    service.createCreatives.assert_not_called()
    service.updateCreatives.assert_not_called()


def test_mock_executes_for_opaque_persisted_sandbox_account_without_vendor_mapping(factory_session) -> None:
    tenant = TenantFactory()
    row = PrincipalFactory(tenant=tenant, platform_mappings={"kevel": {"advertiser_id": "7"}})
    account = AccountFactory(tenant=tenant, sandbox=True)
    AgentAccountAccessFactory(tenant=tenant, principal=row, account=account)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=row.principal_id,
        platform_mappings=row.platform_mappings,
    )
    adapter = MockAdServer.from_connection_config(
        MockConnectionConfig(), identity=identity, advertiser_id=account.account_id
    )
    assert adapter.adapter_principal_id == account.account_id
    buy = BuyToPlaceFactory.build(advertiser_id=account.account_id)
    plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    placed = adapter.execute(plan)
    assert placed.advertiser_id == account.account_id
    assert placed.connection_id == buy.connection_id
    assert placed.media_buy_id == buy.media_buy_id
    assert placed.line_items == {package.package_id: () for package in buy.packages}


def test_complete_carrier_books_and_traffics_through_the_real_mock_interface(factory_session) -> None:
    tenant = TenantFactory()
    row = PrincipalFactory(tenant=tenant)
    principal = PrincipalFactory.make_identity(tenant_id=tenant.tenant_id, principal_id=row.principal_id).principal
    adapter = MockAdServer(
        config={}, principal=principal, tenant_id=tenant.tenant_id, order_name_template=None, tenant_ai_config=None
    )
    creative = CreativeToTraffic(
        creative_id="creative-a",
        format_kind="html5",
        representation=HtmlRepresentation(content="<p>ad</p>"),
        option_sizes=(),
        option_size_ranges=(),
    )
    package = PackageToPlaceFactory.build(package_id="package-a", creatives=(creative,))
    buy = BuyToPlaceFactory.build(packages=(package,), po_number=tenant.tenant_id)
    plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    assert plan.buy.start_time == "asap"
    assert plan.content_hash == adapter.plan(buy).content_hash
    placed = adapter.execute(plan)
    assert placed.media_buy_id == buy.media_buy_id
    assert placed.order_id != placed.media_buy_id
    assert placed.packages[0].budget == 32.5
    assert placed.line_items == {"package-a": ()}

    creative_plan = adapter.plan_creatives(
        placed, [AssignmentToTraffic(package_id="package-a", creative=creative, weight=25)]
    )
    assert isinstance(creative_plan, LegacyCreativePlan)
    (result,) = adapter.execute_creatives(creative_plan)
    assert (result.package_id, result.creative_id, result.outcome.kind) == ("package-a", "creative-a", "success")
    assert result.outcome.platform_creatives
    (asset,) = adapter._media_buys[placed.order_id]["creatives"]
    assert asset["creative"] == creative
    assert asset["package_assignments"][0]["weight"] == 25
    assert asset["package_assignments"][0]["package_id"] == "package-a"
    assert asset["platform_creative_id"] == result.outcome.platform_creatives[0].platform_creative_id
    reused_plan = adapter.plan_creatives(
        placed,
        [
            AssignmentToTraffic(
                package_id="package-a",
                creative=creative.model_copy(update={"requires_upload": False}),
                platform_creatives=result.outcome.platform_creatives,
            )
        ],
    )
    assert isinstance(reused_plan, LegacyCreativePlan)
    (reused,) = adapter.execute_creatives(reused_plan)
    assert reused.outcome.kind == "success"
    assert reused.outcome.platform_creatives == result.outcome.platform_creatives
