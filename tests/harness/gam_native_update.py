"""One actual GAM SDK-held state for native update and transaction contracts."""

from copy import deepcopy
from decimal import Decimal

from src.adapters.gam.client import GAMClientManager
from src.adapters.gam.update_execution import plan_update
from src.core.adapter_types import Budget, Pause, Placement
from tests.harness._base import IntegrationEnv
from tests.helpers.gam_client import SoapObject, _bound, gam_fault, stub_gam_client


class NativeUpdateEnv(IntegrationEnv):
    EXTERNAL_PATCHES = {"gam_client": "src.adapters.gam.client.ad_manager.AdManagerClient"}

    def arrange(self, *, first_pause, fault="refused", same_package=False):
        self.held = {
            str(i): {
                "id": i,
                "orderId": 7,
                "status": "READY",
                "lineItemType": "STANDARD",
                "priority": 8,
                "primaryGoal": {"goalType": "LIFETIME", "unitType": "IMPRESSIONS", "units": 1000},
            }
            for i in (11, 12)
        }
        self.before = deepcopy(self.held)
        self.mutations = 0
        self.fault = fault
        self.client = stub_gam_client()
        self.mock["gam_client"].return_value = self.client
        lines = self.client.GetService("LineItemService")
        lines.getLineItemsByStatement.side_effect = self._read
        lines.updateLineItems.side_effect = self._write
        lines.performLineItemAction.side_effect = self._action
        self.client.GetService("OrderService").getOrdersByStatement.return_value = SoapObject(
            results=[SoapObject(id=7, advertiserId=9, status="APPROVED")], totalResultSetSize=1
        )
        self.client.created_objects[("OrderService", "createOrders")] = [
            SoapObject(id=7, advertiserId=9, status="APPROVED")
        ]
        self.manager = GAMClientManager({"refresh_token": "external-test-refresh-token"}, "123")
        placed = Placement(
            connection_id="conn",
            media_buy_id="buy",
            advertiser_id="9",
            order_id="7",
            line_items={"one": ("11",), "two": ("12",)},
        )
        pause = Pause(package_id="one", paused=True)
        budget = Budget(package_id="one" if same_package else "two", budget=Decimal("20"), volume=2000)
        self.plan = plan_update(placed, [pause, budget] if first_pause else [budget, pause], "UTC")

    def _read(self, statement):
        bound = _bound(statement)
        rows = [deepcopy(row) for key, row in self.held.items() if key == bound["id"]]
        return SoapObject(results=[SoapObject(row) for row in rows], totalResultSetSize=len(rows))

    def _mutate(self, identity, field, value):
        self.mutations += 1
        if self.mutations == 2 and self.fault != "none":
            if self.fault in {"lost-write", "lost-restore"}:
                self.held[identity][field] = deepcopy(value)
            if self.fault == "third-writer":
                self.held["12"]["primaryGoal"]["units"] = 3333
            raise gam_fault("ServerError.SERVER_ERROR")
        if self.mutations > 2 and self.fault == "failed-restore":
            raise gam_fault("PermissionError.PERMISSION_DENIED")
        self.held[identity][field] = deepcopy(value)
        if self.mutations > 2 and self.fault == "lost-restore":
            raise gam_fault("ServerError.SERVER_ERROR")

    def _write(self, objects):
        for row in objects:
            self._mutate(str(row["id"]), "primaryGoal", row["primaryGoal"])
        return deepcopy(objects)

    def _action(self, action, statement):
        identity = _bound(statement)["id"]
        self._mutate(identity, "status", "PAUSED" if action["xsi_type"] == "PauseLineItems" else "READY")
        return SoapObject(numChanges=1)
