"""Simulate vendor effects after the configured connection's planner admits a buy."""

from collections.abc import Callable, Sequence
from typing import Any

from pydantic import SerializeAsAny

from src.adapters.base import AdapterCapabilities
from src.adapters.mock_ad_server import MockAdServer
from src.adapters.mock_operations import MockBuyPlan, MockCreativePlan, MockUpdatePlan
from src.adapters.naming import order_name_intent
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CreativePlan,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    UpdatePlan,
)


class SandboxBuyPlan(MockBuyPlan):
    vendor_plan: SerializeAsAny[Plan]


class SandboxUpdatePlan(MockUpdatePlan):
    vendor_plan: SerializeAsAny[UpdatePlan]


class SandboxCreativePlan(MockCreativePlan):
    vendor_plan: SerializeAsAny[CreativePlan]


class SandboxAdapter(MockAdServer):
    """The configured planner determines admission. Only the simulator executes its decisions."""

    def _bind_planners(
        self,
        *,
        capabilities: AdapterCapabilities,
        buy: Callable[[BuyToPlace[Any]], Plan | PlanRefusal],
        update: Callable[[Placement, Sequence[PackageChange]], UpdatePlan | PlanRefusal],
        creatives: Callable[[Placement, Sequence[AssignmentToTraffic]], CreativePlan | PlanRefusal],
    ) -> None:
        self.capabilities = capabilities
        self._plan_buy = buy
        self._plan_update = update
        self._plan_creatives = creatives

    def plan(self, buy: BuyToPlace[Any]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        decision = self._plan_buy(buy)
        if isinstance(decision, PlanRefusal):
            return decision
        return SandboxBuyPlan(buy=buy, vendor_plan=decision, naming=order_name_intent(buy, self._order_name_template))

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        decision = self._plan_update(placed, changes)
        if isinstance(decision, PlanRefusal):
            return decision
        return SandboxUpdatePlan(placed=placed, changes=tuple(changes), vendor_plan=decision)

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        decision = self._plan_creatives(placed, assignments)
        if isinstance(decision, PlanRefusal):
            return decision
        simulated = super().plan_creatives(placed, assignments)
        if isinstance(simulated, PlanRefusal):
            return simulated
        return SandboxCreativePlan(
            placed=placed,
            assignments=tuple(assignments),
            held_associations=simulated.held_associations,
            vendor_plan=decision,
        )
