"""Real planner decisions with scoped typed simulation execution."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, ClassVar, Literal, Self

from pydantic import SerializeAsAny, computed_field

from src.adapters.base import (
    AdapterCreateRequest,
    AdapterCreateResult,
    AdapterUpdateResult,
    AdServerAdapter,
    _legacy_checked_plan,
    assignment_creative_execution_inputs,
    buy_creative_execution_inputs,
)
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.core.adapter_delivery import CachedLineItemStats, MediaBuyDeliveryInputs
from src.core.adapter_product import LegacyProductInputs
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CreativePlan,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    ProductConfig,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPConfigurationError
from src.core.resolved_identity import ResolvedIdentity
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    AssetStatus,
    CheckMediaBuyStatusResponse,
    MediaPackage,
    Product,
    ReportingPeriod,
    Snapshot,
)
from src.core.stored_package import StoredPackage
from src.core.traffic_carrier import AdapterCreativeAsset, CreativesByPackage


class SandboxBuyPlan[P: ProductConfig](Plan):
    real_plan: SerializeAsAny[Plan]
    buy: BuyToPlace[P]

    @computed_field
    def creative_execution_inputs(self) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
        return buy_creative_execution_inputs(self.buy)


class SandboxUpdatePlan(UpdatePlan):
    real_plan: SerializeAsAny[UpdatePlan]
    placed: SerializeAsAny[Placement]
    changes: tuple[PackageChange, ...]


class SandboxCreativePlan(CreativePlan):
    real_plan: SerializeAsAny[CreativePlan]
    placed: SerializeAsAny[Placement]
    assignments: tuple[AssignmentToTraffic, ...]

    @computed_field
    def creative_execution_inputs(self) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
        return assignment_creative_execution_inputs(self.assignments)


class SandboxAdapter[P: ProductConfig](AdServerAdapter[P]):
    requires_vendor_advertiser: ClassVar[bool] = False
    legacy_review_required_field: ClassVar[str | None] = MockAdServer.legacy_review_required_field

    def __init__(self, planner: AdServerAdapter[P], simulator: MockAdServer, *, connection_id: str) -> None:
        if planner.tenant_id != simulator.tenant_id or planner.principal_id != simulator.principal_id:
            raise AdCPConfigurationError(field="connection_id")
        if simulator.connection_config is None:
            raise AdCPConfigurationError(field="connection_id")
        super().__init__(
            simulator.connection_config,
            simulator.principal,
            tenant_id=simulator.tenant_id,
            advertiser_id=simulator.adapter_principal_id,
        )
        self.manual_approval_required = simulator.manual_approval_required
        self.planner = planner
        self.simulator = simulator
        self.connection_id = connection_id

    @classmethod
    def for_connection(
        cls,
        planner: AdServerAdapter[P],
        identity: ResolvedIdentity,
        *,
        connection_id: str,
        document: Mapping[str, object],
        review_required: bool,
    ) -> Self:
        if identity.account is None:
            raise AdCPConfigurationError(field="account")
        simulation = MockConnectionConfig.model_validate({"config_document": document}, extra="ignore")
        simulator = MockAdServer.from_connection_config(
            simulation, identity=identity, advertiser_id=identity.account.account_id
        )
        simulator.manual_approval_required = review_required
        return cls(planner, simulator, connection_id=connection_id)

    def sync_catalog(self) -> Iterator[Product]:
        return self.simulator.sync_catalog()

    def plan(self, buy: BuyToPlace[P]) -> SandboxBuyPlan[P] | PlanRefusal:
        self._require_connection(buy.connection_id)
        decision = self.planner.plan(buy)
        if isinstance(decision, PlanRefusal):
            return decision
        return SandboxBuyPlan(real_plan=decision, buy=buy)

    def execute(self, plan: Plan) -> Placement:
        accepted = _legacy_checked_plan(plan, SandboxBuyPlan)
        self._require_connection(accepted.buy.connection_id)
        return self.simulator.execute_validated_simulation(
            accepted.buy,
            planned_line_sizes=self.planner.planned_line_item_creative_sizes(accepted.real_plan),
        )

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> SandboxUpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        decision = self.planner.plan_update(placed, changes)
        if isinstance(decision, PlanRefusal):
            return decision
        return SandboxUpdatePlan(real_plan=decision, placed=placed, changes=tuple(changes))

    def execute_update(self, plan: UpdatePlan) -> Placement:
        accepted = _legacy_checked_plan(plan, SandboxUpdatePlan)
        self._require_connection(accepted.placed.connection_id)
        return self.simulator.execute_validated_simulation_update(accepted.placed)

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> SandboxCreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        decision = self.planner.plan_creatives(placed, assignments)
        if isinstance(decision, PlanRefusal):
            return decision
        return SandboxCreativePlan(real_plan=decision, placed=placed, assignments=tuple(assignments))

    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        accepted = _legacy_checked_plan(plan, SandboxCreativePlan)
        self._require_connection(accepted.placed.connection_id)
        return self.simulator.execute_validated_simulation_creatives(accepted.placed, accepted.assignments)

    def report(
        self,
        placed: Placement,
        period: ReportingPeriod,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None = None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        self._require_connection(placed.connection_id)
        return self.simulator.report_simulation(placed, period, delivery_inputs)

    def snapshot(
        self,
        placed: Sequence[Placement],
        *,
        cached_stats: tuple[CachedLineItemStats, ...] | None = None,
    ) -> dict[str, dict[str, Snapshot | None]]:
        if cached_stats is None:
            raise AdCPConfigurationError(field="cached_stats")
        for placement in placed:
            self._require_connection(placement.connection_id)
            self.simulator.known_simulation_buy(placement)
        # Mock measures package aggregates; multiple simulated lines do not
        # require repeated measurements of the same package.
        references = [
            (placement.order_id, package_id, next(iter(line_ids), None))
            for placement in placed
            for package_id, line_ids in placement.line_items.items()
        ]
        return self.simulator.get_packages_snapshot(references, cached_stats=cached_stats)

    def _require_connection(self, connection_id: str) -> None:
        if connection_id != self.connection_id:
            raise AdCPConfigurationError(field="connection_id")

    def prepare_booking_products(self, products: Sequence[Product], save_defaults: Callable[[Product], None]) -> None:
        # The real planner prepares the request's products. Live catalog rows belong to the seller.
        self.planner.prepare_booking_products(products, lambda product: None)

    def validate_media_buy_request(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime | Literal["asap"],
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> list[ErrorProblem]:
        return self.planner.validate_media_buy_request(
            request,
            packages,
            start_time,
            end_time,
            package_pricing_info,
            creatives_by_package=creatives_by_package,
            product_inputs=product_inputs,
        )

    def create_media_buy(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage | None = None,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> AdapterCreateResult:
        return self.simulator.create_media_buy(
            request,
            packages,
            start_time,
            end_time,
            package_pricing_info,
            creatives_by_package=creatives_by_package,
            product_inputs=product_inputs,
        )

    def add_creative_assets(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        return self.simulator.add_creative_assets(media_buy_id, assets, today)

    def associate_creatives(self, line_item_ids: list[str], platform_creative_ids: list[str]) -> list[dict[str, Any]]:
        return self.simulator.associate_creatives(line_item_ids, platform_creative_ids)

    def check_media_buy_status(self, media_buy_id: str, today: datetime) -> CheckMediaBuyStatusResponse:
        return self.simulator.check_media_buy_status(media_buy_id, today)

    def get_media_buy_delivery(
        self,
        media_buy_id: str,
        date_range: ReportingPeriod,
        today: datetime,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        return self.simulator.report_stored_simulation(media_buy_id, date_range, today, delivery_inputs)

    def get_packages_snapshot(
        self,
        package_refs: list[tuple[str, str, str | None]],
        *,
        cached_stats: tuple[CachedLineItemStats, ...],
    ) -> dict[str, dict[str, Snapshot | None]]:
        return self.simulator.get_packages_snapshot(package_refs, cached_stats=cached_stats)

    def update_media_buy(
        self,
        media_buy_id: str,
        action: str,
        package_id: str | None,
        budget: int | float | None,
        today: datetime,
        *,
        packages: Sequence[StoredPackage],
        already_approved: bool = False,
        expected_goal_units: int | None = None,
    ) -> AdapterUpdateResult:
        return self.simulator.update_media_buy(
            media_buy_id,
            action,
            package_id,
            budget,
            today,
            packages=packages,
            already_approved=already_approved,
            expected_goal_units=expected_goal_units,
        )
