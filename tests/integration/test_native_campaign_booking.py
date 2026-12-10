"""Bookings through the real adapters against the external vendor HTTP boundary."""

import json
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest

from src.core.adapter_types import BuyToPlace, PackagePricing, PackageToPlace, PlanRefusal
from tests.factories.product import PricingOptionRequestFactory
from tests.helpers.campaign_adapters import kevel_at, triton_at, vendor_principal
from tests.integration.property_list_helpers import allow_local_origin

pytestmark = pytest.mark.integration


def _buy(config):
    package = PackageToPlace(
        package_id="one",
        product_id="product",
        name="Sidebar",
        delivery_type="guaranteed",
        product_config=config,
        pricing=PackagePricing(option=PricingOptionRequestFactory.build()),
        budget=40,
        unit_cost=5,
        volume=8000,
    )
    return BuyToPlace(
        media_buy_id="buy",
        connection_id="route",
        advertiser_id="999",
        currency="USD",
        total_budget=80,
        start_time=datetime(2027, 1, 1, tzinfo=UTC),
        end_time=datetime(2027, 2, 1, tzinfo=UTC),
        packages=(package, package.model_copy(update={"package_id": "two", "paused": True})),
    )


@pytest.mark.parametrize("vendor", ["kevel", "triton"])
def test_real_campaign_and_flight_identifiers_are_returned(vendor, local_origin_tls, monkeypatch):
    from src.adapters.kevel import KevelProductConfig
    from src.adapters.triton_digital import TritonProductConfig

    allow_local_origin(monkeypatch)
    if vendor == "kevel":
        adapter = kevel_at(local_origin_tls)
        config = KevelProductConfig(priority_id=123)
        responses = [
            (200, b'{"page":1,"items":[]}'),
            (200, b'{"Id":701,"Created":"2026-12-01T04:00:00Z"}'),
            (200, b'{"Id":812}'),
            (200, b'{"Id":913}'),
        ]
    else:
        adapter = triton_at(local_origin_tls, team_id=11)
        config = TritonProductConfig(positions=["midroll"], delivery_methods=["podcast"])
        responses = [
            (200, b'{"data":[],"total":0}'),
            (200, b'{"id":701,"creation_time":"2026-12-01T04:00:00Z"}'),
            (200, b'{"id":812}'),
            (200, b'{"id":913}'),
        ]
    adapter.connection_id = "route"
    local_origin_tls.respond_in_sequence(responses)
    plan = adapter.plan(_buy(config))
    assert local_origin_tls.hits == 0
    assert not isinstance(plan, PlanRefusal)
    placed = adapter.execute(plan)
    assert (placed.media_buy_id, placed.advertiser_id, placed.order_id) == ("buy", "999", "701")
    assert placed.line_items == {"one": ("812",), "two": ("913",)}
    assert [r.method for r in local_origin_tls.requests] == ["GET", "POST", "POST", "POST"]
    campaign, flight, next_flight = local_origin_tls.requests[1:]
    if vendor == "kevel":
        assert campaign.json()["AdvertiserId"] == 999
        assert campaign.json()["IsActive"] is False
        assert (flight.json()["PriorityId"], flight.json()["CampaignId"], flight.json()["GoalType"]) == (123, 701, 1)
        assert next_flight.json()["IsActive"] is False
    else:
        assert campaign.headers["X-Scope"] == "OrganizationId 5"
        assert campaign.json()["team_id"] == 11
        assert campaign.json()["status"] == "draft"
        assert flight.json()["campaign_id"] == 701
        assert flight.json()["delivery_methods"] == ["podcast"]
        assert next_flight.json()["status"] == "paused"

    assert placed.creative_deadline == datetime(2026, 12, 3, 4, tzinfo=UTC)
    id_key, name_key, rows_key = ("Id", "Name", "items") if vendor == "kevel" else ("id", "name", "data")
    campaign_row = {**json.loads(responses[1][1]), name_key: campaign.json()[name_key]}
    flight_rows = [
        {id_key: line_id, name_key: req.json()[name_key]}
        for line_id, req in zip((812, 913), (flight, next_flight), strict=True)
    ]

    replay = []
    for rows in ([campaign_row], flight_rows):
        replay.append((200, json.dumps({rows_key: rows, "total": len(rows), "page": 1}).encode()))
        if vendor == "kevel":
            replay.append((200, b'{"page":2,"items":[]}'))
    local_origin_tls.respond_in_sequence(replay)
    assert adapter.execute(plan) == placed
    assert [r.method for r in local_origin_tls.requests[4:]] == ["GET"] * len(replay)


@pytest.fixture
def broadstreet_booking(local_origin_tls, monkeypatch):
    from src.adapters.broadstreet.adapter import BroadstreetAdapter
    from src.adapters.broadstreet.client import BroadstreetClient
    from src.adapters.broadstreet.schemas import BroadstreetProductConfig

    allow_local_origin(monkeypatch)
    adapter = BroadstreetAdapter(
        config={"api_key": "test-token", "network_id": "456"},
        principal=vendor_principal("broadstreet"),
        tenant_id="test_tenant",
    )
    adapter.client = BroadstreetClient(access_token="test-token", network_id="456", base_url=local_origin_tls.base_url)
    adapter.connection_id = "route"
    buy = _buy(BroadstreetProductConfig(targeted_zone_ids=["zone-one"]))
    plan = adapter.plan(buy.model_copy(update={"packages": (buy.packages[0],)}))
    assert not isinstance(plan, PlanRefusal)
    return adapter, plan


def test_broadstreet_retry_returns_the_original_creative_deadline(broadstreet_booking, local_origin_tls):
    adapter, plan = broadstreet_booking
    row = {"id": 701, "name": plan.name, "created_at": "2026-12-01T04:00:00Z"}
    local_origin_tls.respond_in_sequence(
        [
            (200, b'{"campaigns":[]}'),
            (200, json.dumps({"campaign": row}).encode()),
            (200, json.dumps({"campaigns": [row]}).encode()),
        ]
    )
    placed = adapter.execute(plan)
    assert placed.creative_deadline == datetime(2026, 12, 3, 4, tzinfo=UTC)
    assert adapter.execute(plan) == placed
    assert [r.method for r in local_origin_tls.requests] == ["GET", "POST", "GET"]


def test_broadstreet_truncated_create_receipt_deletes_only_its_observed_campaign(broadstreet_booking, local_origin_tls):
    from src.core.exceptions import AdCPAdapterError

    adapter, plan = broadstreet_booking
    sibling = {"id": 42, "name": "Another booking"}
    owned = {"id": 701, "name": plan.name}
    local_origin_tls.respond_in_sequence(
        [
            (200, json.dumps({"campaigns": [sibling]}).encode()),
            (200, b'{"campaign":'),
            (200, json.dumps({"campaigns": [sibling, owned]}).encode()),
            (204, b""),
        ]
    )
    with pytest.raises(AdCPAdapterError) as error:
        adapter.execute(plan)
    assert [placement.order_id for placement in error.value.internal_detail.compensated] == ["701"]
    assert [request.method for request in local_origin_tls.requests] == ["GET", "POST", "GET", "DELETE"]
    assert urlsplit(local_origin_tls.last_request.path).path == "/networks/456/advertisers/999/campaigns/701"


def test_triton_unconfigured_campaign_refuses_before_writing(local_origin_tls):
    from src.adapters.triton_digital import TritonProductConfig

    adapter = triton_at(local_origin_tls, organization_id=None)
    adapter.connection_id = "route"
    plan = adapter.plan(_buy(TritonProductConfig()))
    assert isinstance(plan, PlanRefusal)
    assert {"organization_id", "team_id", "positions", "delivery_methods"} <= {p.field for p in plan.problems}
    assert local_origin_tls.hits == 0


@pytest.mark.parametrize("vendor", ["kevel", "triton"])
def test_later_flight_failure_removes_only_the_new_campaign(vendor, local_origin_tls, monkeypatch):
    from src.adapters.kevel import KevelProductConfig
    from src.adapters.triton_digital import TritonProductConfig
    from src.core.exceptions import AdCPSalesAgentError

    allow_local_origin(monkeypatch)
    if vendor == "kevel":
        adapter = kevel_at(local_origin_tls)
        config = KevelProductConfig(priority_id=123)
        before_failure = [{"page": 1, "items": []}, {"Id": 701}, {"Id": 812}]
        rollback = [{"Id": 701, "IsDeleted": True}]
        expected_undo = ("PUT", "/campaign/701", {"IsDeleted": True})
    else:
        adapter = triton_at(local_origin_tls, team_id=11)
        config = TritonProductConfig(positions=["midroll"], delivery_methods=["podcast"])
        before_failure = [{"data": [], "total": 0}, {"id": 701}, {"id": 812}]
        rollback = [{"id": 701, "status": "draft", "version": 4}, {"id": 701, "status": "archived"}]
        expected_undo = ("PATCH", "/campaigns/701", {"status": "archived", "version": 4})
    responses = [(200, json.dumps(row).encode()) for row in before_failure]
    responses.append((409, b'{"error":"conflict"}'))
    responses.extend((200, json.dumps(row).encode()) for row in rollback)
    local_origin_tls.respond_in_sequence(responses)
    plan = adapter.plan(_buy(config))
    assert not isinstance(plan, PlanRefusal)
    with pytest.raises(AdCPSalesAgentError) as caught:
        adapter.execute(plan)
    assert caught.value.internal_detail.compensated[0].line_items == {"one": ("812",)}
    undo = local_origin_tls.requests[-1]
    assert (undo.method, undo.path, undo.json()) == expected_undo


@pytest.mark.parametrize("vendor", ["kevel", "triton"])
def test_failed_second_package_budget_restores_first_flight_only(vendor, local_origin_tls, monkeypatch):
    from src.core.adapter_types import Budget, Placement, UpdatePlan
    from src.core.exceptions import AdCPSalesAgentError

    allow_local_origin(monkeypatch)
    adapter = kevel_at(local_origin_tls) if vendor == "kevel" else triton_at(local_origin_tls)
    placed = Placement(
        connection_id="route",
        media_buy_id="buy",
        advertiser_id="999",
        order_id="701",
        line_items={"first": ("812",), "second": ("913",)},
    )
    plan = adapter.plan_update(
        placed,
        [
            Budget(package_id="first", budget=80, volume=16000),
            Budget(package_id="second", budget=80, volume=16000),
        ],
    )
    assert isinstance(plan, UpdatePlan)
    if vendor == "kevel":
        before = b'{"Impressions":8000}'
        after = b'{"Impressions":16000}'
        expected = {"Impressions": 8000}
        path = "/flight/812"
        method = "PUT"
    else:
        before = b'{"goal":8000,"version":1}'
        after = b'{"goal":16000,"version":2}'
        expected = {"goal": 8000, "version": 2}
        path = "/flights/812"
        method = "PATCH"
    local_origin_tls.respond_in_sequence(
        [
            (200, before),
            (200, after),
            (200, before),
            (409, b'{"error":"conflict"}'),
            (200, before),
            (200, after),
            (200, before),
        ]
    )
    with pytest.raises(AdCPSalesAgentError):
        adapter.execute_update(plan)
    undo = local_origin_tls.requests[-1]
    assert (undo.method, undo.path, undo.json()) == (method, path, expected)


@pytest.mark.requires_db
@pytest.mark.parametrize("configured", [True, False], ids=["configured", "missing_product_setting"])
@pytest.mark.parametrize(
    ("vendor", "credentials", "settings", "required_setting", "responses", "line_item_ids"),
    [
        (
            "broadstreet",
            {"network_id": "456", "api_key": "test-key"},
            {"targeted_zone_ids": ["zone-one"], "automation_mode": "automatic"},
            "targeted_zone_ids",
            [
                {"campaigns": []},
                {"campaign": {"id": 701}},
                {"campaign": {"id": 701, "paused": True}},
                {"campaign": {"id": 701, "paused": False}},
            ],
            [],
        ),
        (
            "kevel",
            {"network_id": 456, "api_key": "test-key"},
            {"priority_id": 123},
            "priority_id",
            [
                {"items": [], "page": 1},
                {"Id": 701},
                {"Id": 812},
                {"Id": 701, "IsActive": False},
                {"Id": 701, "IsActive": True},
            ],
            ["812"],
        ),
        (
            "triton",
            {"organization_id": 5, "team_id": 11, "auth_token": "test-token"},
            {"positions": ["midroll"], "delivery_methods": ["podcast"]},
            "positions",
            [
                {"data": [], "total": 0},
                {"id": 701},
                {"id": 812},
                {"id": 701, "status": "draft", "version": 1},
                {"id": 701, "status": "approved", "version": 2},
            ],
            ["812"],
        ),
    ],
)
def test_registered_campaign_booking_via_rest(
    integration_db,
    local_origin_tls,
    monkeypatch,
    vendor,
    credentials,
    settings,
    required_setting,
    responses,
    line_item_ids,
    configured,
):
    """The public seller builds the configured adapter and records the external origin's campaign and flight IDs."""
    from src.adapters.broadstreet.client import BroadstreetClient
    from src.core.database.models import MediaBuyPlacement, PackagePlacement
    from src.core.database.repositories.product import ProductRepository
    from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
    from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory
    from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
    from tests.harness.transport import Transport

    allow_local_origin(monkeypatch)
    if vendor == "broadstreet":
        monkeypatch.setattr(BroadstreetClient, "DEFAULT_BASE_URL", local_origin_tls.base_url)
    else:
        credentials = {**credentials, "base_url": local_origin_tls.base_url}
    local_origin_tls.respond_in_sequence([(200, json.dumps(row).encode()) for row in responses])
    with MediaBuyTransactionEnv() as env:
        tenant, buyer = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        tenant.ad_server = vendor
        buyer.platform_mappings = {vendor: {"advertiser_id": "999"}}
        connection = tenant.adapter_config
        connection.adapter_type = vendor
        connection.config_json = credentials
        connection_id = connection.connection_id
        product, pricing = env.setup_product_chain(tenant, connection_id=connection_id)
        if not configured:
            settings = {key: value for key, value in settings.items() if key != required_setting}
        ProductRepository(env.get_session(), tenant.tenant_id).set_connection_config(product, connection_id, settings)
        env.get_session().commit()
        payload = CreateMediaBuyRequestFactory.payload(
            account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            packages=[
                PackageRequestFactory.payload(
                    product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                )
            ],
        )
        result = env.call_via(Transport.REST, **payload)
        if not configured:
            result.assert_wire_error("CONFIGURATION_ERROR", field=required_setting)
            assert local_origin_tls.hits == 0
            assert env.query(MediaBuyPlacement, connection_id=connection_id) == []
            return
        assert not result.is_error, result.wire_error_envelope
        wire = result.require_wire()
        assert wire["status"] == "completed"
        buy_id = wire["media_buy_id"]
        [package] = wire["packages"]
        [placement] = env.query(MediaBuyPlacement, media_buy_id=buy_id, connection_id=connection_id)
        assert (placement.order_id, placement.advertiser_id) == ("701", "999")
        [flight] = env.query(PackagePlacement, media_buy_id=buy_id, package_id=package["package_id"])
        assert flight.line_item_ids == line_item_ids
        requests = local_origin_tls.requests
        campaign = requests[1]
        activation = requests[-1]
        if vendor == "broadstreet":
            assert (urlsplit(activation.path).path, activation.json()) == ("/1/campaigns/701", {"paused": False})
            assert urlsplit(campaign.path).path == "/networks/456/advertisers/999/campaigns"
            assert campaign.json()["name"] == f"AdCP-{connection_id}-{buy_id}"
        elif vendor == "kevel":
            assert (activation.path, activation.json()) == ("/campaign/701", {"IsActive": True})
            assert campaign.json()["AdvertiserId"] == 999
            assert requests[2].json()["PriorityId"] == 123
        else:
            assert (activation.path, activation.json()) == ("/campaigns/701", {"status": "approved", "version": 1})
            assert campaign.json()["advertiser_id"] == 999
            assert requests[2].json()["delivery_methods"] == ["podcast"]
        methods = [request.method for request in requests]
        creation = ["GET", "POST", "POST"] if line_item_ids else ["GET", "POST"]
        assert methods == [*creation, "GET", "PATCH" if vendor == "triton" else "PUT"]

        replay = env.call_via(Transport.REST, **payload)
        assert not replay.is_error, replay.wire_error_envelope
        assert replay.require_wire()["media_buy_id"] == buy_id
        assert [request.method for request in local_origin_tls.requests] == methods
