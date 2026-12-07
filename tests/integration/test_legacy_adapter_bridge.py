"""The new internal contract reaches real legacy adapters before core's cutover.

There is no wire caller for this seam yet. Mock's real booking/upload and Kevel's
counterparty calls grade the bridge rather than patching its old methods.
"""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest
from google.auth.credentials import AnonymousCredentials

from src.adapters.base import LegacyAdServerAdapter, LegacyCreativePlan, LegacyPlacement, LegacyPlan, LegacyUpdatePlan
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel, KevelConnectionConfig
from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_types import AssignmentToTraffic, Budget, Flight, NoProductConfig, Pause, PlanRefusal
from src.core.database.repositories.workflow import WorkflowRepository
from src.core.errors.details import CapabilityRefusalDetails
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPConfigurationError
from src.core.stored_package import StoredPackage
from src.core.traffic_carrier import CreativeToTraffic, HtmlRepresentation, MediaRepresentation
from tests.factories import PrincipalFactory, TenantFactory
from tests.factories.account import AccountFactory, AgentAccountAccessFactory
from tests.factories.adapter import BuyToPlaceFactory, CreativeToTrafficFactory, PackageToPlaceFactory
from tests.helpers.gam_client import SoapObject, stub_gam_client

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class _KevelCounterparty:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.creative_id: int | None = 91
        self.flight_name = "A display name unlike package-a"

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        self.calls.append((method, path, kwargs))
        if method == "POST" and path == "/creative":
            return httpx.Response(200, json={"Id": self.creative_id})
        if method == "POST" and path == "/campaign":
            return httpx.Response(200, json={"Id": 19})
        if method == "POST" and path == "/flight":
            self.flight_name = kwargs["json"]["Name"]
            return httpx.Response(200, json={"Id": 23})
        return httpx.Response(200, json={"items": [{"Name": self.flight_name, "Id": 23, "Price": 99.0}]})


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


def test_kevel_creation_update_and_association_keep_actual_flight_id(kevel_bridge) -> None:
    adapter, _, vendor = kevel_bridge
    package = PackageToPlaceFactory.build(package_id="package-a", name="A display name unlike package-a")
    buy = BuyToPlaceFactory.build(advertiser_id="7", packages=(package,))
    plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    placed = adapter.execute(plan)
    assert placed.line_items == {"package-a": ("23",)}
    vendor.calls.clear()
    update = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
    assert isinstance(update, LegacyUpdatePlan)
    adapter.execute_update(update)
    assert vendor.calls == [("PUT", "/flight/23", {"json": {"Impressions": 20000}})]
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
    assert vendor.calls[-1][2]["json"] == {"CreativeId": 91, "FlightId": 23, "IsActive": True}
    assert vendor.calls[0][2]["json"]["Body"] == (
        "<a href='https://advertiser.example/a&#x27;b' target='_blank'>"
        "<img src='https://cdn.example/a&#x27;b.png'/></a>"
    )


def test_core_decided_gam_update_executes_without_second_review_but_old_default_parks(factory_session) -> None:
    tenant = TenantFactory(ad_server="google_ad_manager")
    row = PrincipalFactory(tenant=tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "7"}})
    principal = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id, principal_id=row.principal_id, platform_mappings=row.platform_mappings
    ).principal
    line_item = SoapObject(id=23, costPerUnit={"microAmount": 3250000}, primaryGoal={"units": 10000})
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
        plan = adapter.plan_update(placed, [Budget(package_id="package-a", budget=Decimal("65"), volume=20000)])
        assert isinstance(plan, LegacyUpdatePlan)
        adapter.execute_update(plan)
        expected = [SoapObject(id=23, costPerUnit={"microAmount": 3250000}, primaryGoal={"units": 20000})]
        service = client.GetService("LineItemService")
        service.updateLineItems.assert_called_once_with(expected)
        workflows = WorkflowRepository(factory_session, tenant.tenant_id)
        assert workflows.list_by_tenant() == []
        adapter.update_media_buy(
            "19", "update_package_budget", "package-a", 97.5, datetime.now(UTC), packages=placed.packages
        )
        assert len(workflows.list_by_tenant()) == 1
        service.updateLineItems.assert_called_once_with(expected)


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
