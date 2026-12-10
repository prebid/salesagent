"""One real two-package GAM update, shared by integration and cross-transport BDD."""

from copy import deepcopy
from decimal import Decimal

from src.core.database.models import MediaBuy, MediaPackage
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.request import (
    CreateMediaBuyRequestFactory,
    PackageRequestFactory,
    UpdateMediaBuyRequestFactory,
)
from tests.harness._realize import realize_e2e
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.transport import Transport
from tests.helpers.gam_client import _bound, gam_fault
from tests.helpers.placement_reporting import booked_package_items


def _archive_on_configured_network(self, archived):
    """Use a real archival refusal, never an injected SOAP answer, on the live server."""
    assert archived, "a synthetic ServerError cannot be arranged on a real GAM network"
    network = self._configured_network()
    network.archive_line_item(self._line_item_ids[1])
    assert self.gam_line_item(self._line_item_ids[1])["isArchived"] is True


def _live_vendor_state(self):
    """A compensation necessarily changes GAM's read-only lastModified metadata."""
    network = self._configured_network()
    for item_id in self._line_item_ids:
        network.name(item_id, item_id)
    fields = ("id", "orderId", "costType", "costPerUnit", "primaryGoal", "isArchived")
    return [{field: item.get(field) for field in fields} for item in self._held_vendor_items()]


def _assert_live_refusal_arranged(self):
    """Both original goals/prices and the actual second archival were read from GAM."""
    assert [item["primaryGoal"]["units"] for item in self._before_vendor] == [200_000, 200_000]
    assert self._before_vendor[1]["isArchived"] is True


class GamUpdateCompensationEnv(MediaBuyTransactionEnv):
    """Only the external SOAP boundary can fail; seller/controller/database stay real."""

    def prepare_later_budget_refusal(self, *, archived=False, fail_restoration=False, lose_second_response=False):
        """GAM accepts the first budget; the second is refused externally."""
        update = self.prepare_budget_update(archived=archived)
        self._lose_second_response = lose_second_response
        self._fail_restoration = fail_restoration
        self._arrange_later_refusal(archived)
        self._before_vendor = deepcopy(self._vendor_state())
        return update

    def prepare_budget_update(self, *, archived=False):
        """Book two real seller packages and capture their original GAM state."""
        tenant, _principal = self.setup_default_data(human_review_required=False)
        self.setup_default_account()
        products_and_pricing = [
            self.setup_product_chain(tenant, product_id=product_id, pricing_options=[{"rate": Decimal("5.00")}])
            for product_id in ("prod_1", "prod_2")
        ]
        self.sell_through_gam(
            advertiser_id="5000001",
            products=[product for product, _ in products_and_pricing],
            implementation_config={"primary_goal_type": "LIFETIME"},
        )
        account = {"account_id": DEFAULT_TEST_ACCOUNT_ID}
        created = self.call_via(
            Transport.REST,
            **CreateMediaBuyRequestFactory.payload(
                account=account,
                packages=[
                    PackageRequestFactory.payload(
                        product_id=product.product_id,
                        pricing_option_id=pricing.pricing_option_id,
                        budget=1000.0 if archived else 5000.0,
                        pacing="asap",
                    )
                    for product, pricing in products_and_pricing
                ],
                start_time=self.clock.future_iso(1),
                end_time=self.clock.future_iso(31),
            ),
        )
        media_buy_id = created.require_wire()["media_buy_id"]
        packages = sorted(self.query(MediaPackage, media_buy_id=media_buy_id), key=lambda row: row.package_id)
        assert len(packages) == 2
        package_ids = [row.package_id for row in packages]
        booked = booked_package_items(self.get_session(), self.tenant_id, media_buy_id)
        line_item_ids = [booked[package_id] for package_id in package_ids]

        def seller_state():
            self.get_session().expire_all()
            buy = self.get_one(MediaBuy, media_buy_id=media_buy_id)
            rows = sorted(self.query(MediaPackage, media_buy_id=media_buy_id), key=lambda row: row.package_id)
            return deepcopy(
                (buy.revision, buy.budget, buy.raw_request, [(row.budget, row.package_config) for row in rows])
            )

        self._seller_state = seller_state
        self._before_seller = seller_state()
        self._line_item_ids = line_item_ids
        self._expected_first_goal = 300_000 if archived else 1_200_000
        self._before_vendor = deepcopy(self._vendor_state())
        return UpdateMediaBuyRequestFactory.payload(
            account=account,
            media_buy_id=media_buy_id,
            revision=self._before_seller[0],
            packages=[
                {"package_id": package_id, "budget": budget}
                for package_id, budget in zip(
                    package_ids, (1500.0, 1200.0) if archived else (6000.0, 7000.0), strict=True
                )
            ],
        )

    @realize_e2e(_archive_on_configured_network)
    def _arrange_later_refusal(self, archived):
        """The SOAP stand-in models Google's documented archived-line-item rule."""
        service = self.mock["gam_client"].return_value.GetService("LineItemService")
        read = service.getLineItemsByStatement.side_effect
        accept = service.updateLineItems.side_effect
        self._accepted_goals, self._refused_ids = [], []
        self._failed_restorations = []
        if archived:
            held = self.mock["gam_client"].return_value.created_objects[("LineItemService", "createLineItems")]
            [second] = [item for item in held if str(item["id"]) == self._line_item_ids[1]]
            second["isArchived"] = True

        def read_line_items(statement):
            # SOAP answers are detached and PQL selects the requested line item. The shared
            # stand-in otherwise returns all rows with shallow nested values.
            answer = deepcopy(read(statement))
            if statement and (item_id := _bound(statement).get("lineItemId")) is not None:
                answer["results"] = [row for row in answer["results"] if str(row["id"]) == item_id]
            return answer

        def update_line_items(objects):
            [item] = objects
            item_id = str(item["id"])
            if (
                self._fail_restoration
                and item_id == self._line_item_ids[0]
                and self._accepted_goals
                and item["primaryGoal"]["units"] == self._before_vendor[0]["primaryGoal"]["units"]
            ):
                self._failed_restorations.append((item_id, item["primaryGoal"]["units"]))
                raise gam_fault("PermissionError.PERMISSION_DENIED")
            if archived and item.get("isArchived"):
                self._refused_ids.append(item_id)
                raise gam_fault("LineItemError.UPDATE_ARCHIVED_LINE_ITEM_NOT_ALLOWED")
            second_write = item_id == self._line_item_ids[1] and item["primaryGoal"]["units"] == 1_400_000
            if second_write:
                self._refused_ids.append(item_id)
                if not self._lose_second_response:
                    raise gam_fault("ServerError.SERVER_ERROR")
            answer = accept(deepcopy(objects))
            self._accepted_goals.append((item_id, item["primaryGoal"]["units"]))
            if second_write:
                # The v202602 LineItemService documents a committed mutation for this fault.
                raise gam_fault("InternalApiError.ERROR_GENERATING_RESPONSE")
            return answer

        service.getLineItemsByStatement.side_effect = read_line_items
        service.updateLineItems.side_effect = update_line_items

    def _held_vendor_items(self):
        return [self.gam_line_item(item_id) for item_id in self._line_item_ids]

    @realize_e2e(_live_vendor_state)
    def _vendor_state(self):
        """In process, compare the entire held value as well as goal, price and identity."""
        return self._held_vendor_items()

    @realize_e2e(_assert_live_refusal_arranged)
    def _assert_refusal_arranged(self):
        """The SOAP server accepted the first mutation and refused the second."""
        assert self._accepted_goals[0] == (self._line_item_ids[0], self._expected_first_goal), (
            "the first vendor mutation never succeeded"
        )
        if self._lose_second_response:
            assert self._accepted_goals[1] == (self._line_item_ids[1], 1_400_000)
        assert self._refused_ids == [self._line_item_ids[1]], "the later vendor mutation was not refused"

    def assert_refused_budget_update_restored(self):
        """The refusal followed a real accepted write and changed neither seller nor GAM."""
        self._assert_refusal_arranged()
        assert self._seller_state() == self._before_seller, "the refused request changed seller rows or revision"
        assert self._vendor_state() == self._before_vendor, (
            "the refused request left its earlier budget/goal mutation in GAM"
        )

    def assert_failed_budget_restoration_state(self):
        """The undo was attempted and refused: seller rolled back, first vendor goal remains."""
        self._assert_refusal_arranged()
        first_id = self._line_item_ids[0]
        original_units = self._before_vendor[0]["primaryGoal"]["units"]
        assert self._failed_restorations == [(first_id, original_units)]
        assert self._accepted_goals == [(first_id, self._expected_first_goal)]
        assert self._seller_state() == self._before_seller, "failed compensation committed seller changes"
        residual = deepcopy(self._before_vendor)
        residual[0]["primaryGoal"]["units"] = self._expected_first_goal
        assert self._vendor_state() == residual, "the failure report does not match actual residual vendor state"

    def assert_failed_restoration_log(self, text):
        """An operator can identify both refusals and the precise un-restored vendor goal."""
        assert "ServerError.SERVER_ERROR" in text
        assert "PermissionError.PERMISSION_DENIED" in text
        assert f"GAM restoration line_item_id={self._line_item_ids[0]}" in text
        assert f"prior primaryGoal.units={self._before_vendor[0]['primaryGoal']['units']}" in text
        assert f"acknowledged units={self._expected_first_goal}" in text
