"""Wire, dispatch and persistence checks for native updates of booked packages."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from src.core.database.models import MediaPackage, WorkflowStep
from src.core.schemas import UpdateMediaBuyRequest
from tests.factories import MediaBuyFactory, MediaPackageFactory, StoredPlacementFactory
from tests.factories.core import set_adapter_test_behavior
from tests.factories.media_buy import booked_request
from tests.factories.request import fresh_idempotency_key
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.media_buy_dual import seed_booked_update_package
from tests.harness.transport import Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def offered_placements():
    return None


@pytest.fixture
def booked(integration_db, offered_placements):
    with MediaBuyTransactionEnv() as env:
        tenant, principal, product, option = env.setup_media_buy_data()
        product.property_targeting_allowed = True
        product.placements = offered_placements
        buy = MediaBuyFactory(
            tenant=tenant,
            principal=principal,
            status="active",
            revision=7,
            raw_request=booked_request(product, option, *(f"pkg_{i}" for i in range(3))),
        )
        packages = [
            seed_booked_update_package(env, buy, product, option, package_id=f"pkg_{i}", budget=Decimal("5000"))
            for i in range(3)
        ]
        yield env, buy, packages


def _update(env, buy, **changes):
    return env.call_via(
        Transport.REST,
        req=UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key=fresh_idempotency_key(),
            media_buy_id=buy.media_buy_id,
            **changes,
        ),
    )


def test_package_budgets_reach_the_adapter_and_workflow_in_request_order(booked):
    env, buy, packages = booked
    env.get_currency_limit("USD").max_daily_package_spend = None
    env._commit_factory_data()
    requested = [{"package_id": pkg.package_id, "budget": 15000 + i} for i, pkg in enumerate(packages)]
    wire = _update(env, buy, packages=requested).require_wire()
    assert wire["media_buy_id"] == buy.media_buy_id
    assert {row["package_id"]: row["budget"] for row in wire["affected_packages"]} == {
        row["package_id"]: row["budget"] for row in requested
    }
    assert env.adapter_update_changes() == [{"kind": "budget", "package_id": row["package_id"]} for row in requested]
    stored = env.query(MediaPackage, media_buy_id=buy.media_buy_id)
    budgets = {pkg.package_id: pkg.budget for pkg in stored}
    assert [budgets[row["package_id"]] for row in requested] == [row["budget"] for row in requested]
    [step] = env.query(WorkflowStep, tool_name="update_media_buy")
    assert step.request_data["media_buy_id"] == buy.media_buy_id
    assert [(p["package_id"], p["budget"]) for p in step.request_data["packages"]] == [
        (p["package_id"], p["budget"]) for p in requested
    ]


def test_flight_update_sends_and_stores_both_dates(booked):
    env, buy, _ = booked
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=5)
    end = start + timedelta(days=30)
    wire = _update(env, buy, start_time=start, end_time=end).require_wire()
    assert wire["status"] == "completed"
    assert env.adapter_update_changes() == [{"kind": "flight", "package_id": None}]
    env.get_session().refresh(buy)
    assert (buy.start_time, buy.end_time) == (start, end)


def test_property_list_update_replaces_the_stored_list_and_reaches_the_adapter(booked):
    env, buy, packages = booked
    pkg = packages[0]
    for list_id in ("original", "replacement"):
        overlay = {"property_list": {"agent_url": "https://gov.example", "list_id": list_id}}
        wire = _update(env, buy, packages=[{"package_id": pkg.package_id, "targeting_overlay": overlay}]).require_wire()
        assert wire["status"] == "completed"
        env.get_session().refresh(pkg)
        assert pkg.package_config["targeting_overlay"]["property_list"]["list_id"] == list_id
    assert env.adapter_update_changes() == [{"kind": "targeting", "package_id": pkg.package_id}] * 2


@pytest.mark.parametrize(
    ("extra", "code"), [({}, "SERVICE_UNAVAILABLE"), ({"rate_limit_retry_after": 15}, "RATE_LIMITED")]
)
def test_native_adapter_refusal_leaves_package_and_revision_unchanged(booked, extra, code):
    env, buy, packages = booked
    pkg = packages[0]
    set_adapter_test_behavior(env, env.tenant_id, fail_on_update=True, **extra)
    result = _update(env, buy, packages=[{"package_id": pkg.package_id, "budget": 7000}])
    result.assert_wire_error(code, recovery="transient", retry_after=extra.get("rate_limit_retry_after"))
    assert env.adapter_update_changes() == [{"kind": "budget", "package_id": pkg.package_id}]
    env.get_session().refresh(buy)
    env.get_session().refresh(pkg)
    assert (buy.revision, pkg.budget) == (7, Decimal("5000"))


@pytest.mark.parametrize("status", ["rejected", "canceled", "completed"])
@pytest.mark.parametrize("action", ["pause", "budget"])
def test_terminal_state_rejects_buyer_action_before_vendor_dispatch(booked, status, action):
    env, buy, packages = booked
    buy.status = status
    env._commit_factory_data()
    changes = (
        {"paused": True}
        if action == "pause"
        else {"packages": [{"package_id": packages[0].package_id, "budget": 7000}]}
    )
    _update(env, buy, **changes).assert_wire_error("INVALID_STATE")
    assert env.adapter_update_changes() == []
    env.get_session().refresh(buy)
    assert (buy.status, buy.revision) == (status, 7)


@pytest.mark.parametrize("delta", [0, -1])
@pytest.mark.parametrize("changed", ["start_time", "end_time", "both"])
def test_invalid_flight_uses_the_stored_date_when_only_one_is_sent(booked, changed, delta):
    env, buy, _ = booked
    now = datetime.now(UTC).replace(microsecond=0)
    buy.start_time, buy.end_time = now, now + timedelta(days=10)
    env._commit_factory_data()
    start, end = buy.start_time, buy.end_time
    if changed == "start_time":
        changes = {"start_time": end - timedelta(days=delta)}
    elif changed == "end_time":
        changes = {"end_time": start + timedelta(days=delta)}
    else:
        changes = {"start_time": end, "end_time": end + timedelta(days=delta)}
    _update(env, buy, **changes).assert_wire_error("INVALID_REQUEST", field="end_time")
    assert env.adapter_update_changes() == []
    env.get_session().refresh(buy)
    assert (buy.start_time, buy.end_time, buy.revision) == (start, end, 7)


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("foreign-package", "PACKAGE_NOT_FOUND"),
        ("missing-package", "PACKAGE_NOT_FOUND"),
        ("unserved-currency", "UNSUPPORTED_FEATURE"),
        ("daily-cap", "BUDGET_EXCEEDED"),
    ],
)
def test_refused_package_budget_leaves_the_booked_buy_unchanged(booked, case, code):
    env, buy, packages = booked
    package_id = packages[0].package_id
    if case == "foreign-package":
        other = MediaBuyFactory(tenant=buy.tenant, principal=buy.principal, status="active")
        package_id = MediaPackageFactory(media_buy=other, package_id="foreign-only-package").package_id
    elif case == "missing-package":
        package_id = "unbooked"
    elif case == "unserved-currency":
        buy.currency = "EUR"
    elif case == "daily-cap":
        env.get_currency_limit("USD").max_daily_package_spend = Decimal("1")
    env._commit_factory_data()
    result = _update(env, buy, packages=[{"package_id": package_id, "budget": 100000}])
    result.assert_wire_error(code)
    assert env.adapter_update_changes() == []
    env.get_session().refresh(packages[0])
    assert packages[0].budget == Decimal("5000")


@pytest.mark.parametrize("member", ["creative_ids", "creative_assignments"])
def test_update_reports_each_absent_creative_and_leaves_existing_assignments_unchanged(booked, member):
    from src.core.database.models import CreativeAssignment

    env, buy, packages = booked
    missing = ["unavailable-one", "unavailable-two"]
    value = missing if member == "creative_ids" else [{"creative_id": key} for key in missing]
    result = _update(env, buy, packages=[{"package_id": packages[0].package_id, member: value}])
    result.assert_wire_error("CREATIVE_NOT_FOUND", details={"missing_creative_ids": missing})
    assert env.query(CreativeAssignment, media_buy_id=buy.media_buy_id) == []
    assert env.adapter_update_changes() == []


@pytest.mark.parametrize(
    ("offered_placements", "code"),
    [
        ([StoredPlacementFactory(placement_id="homepage_atf", name="Homepage")], "VALIDATION_ERROR"),
        (None, "UNSUPPORTED_FEATURE"),
    ],
    ids=["unknown-placement", "product-without-placements"],
)
def test_invalid_creative_placement_is_refused_before_assignment(booked, offered_placements, code):
    from src.core.database.models import CreativeAssignment, Product
    from tests.factories import CreativeFactory

    env, buy, packages = booked
    package = packages[0]
    product = env.get_one(Product, tenant_id=buy.tenant_id, product_id=package.package_config["product_id"])
    creative = CreativeFactory(tenant=buy.tenant, principal=buy.principal, approved=True)
    env._commit_factory_data()
    requested = {"creative_id": creative.creative_id, "weight": 100, "placement_ids": ["unknown"]}
    result = _update(env, buy, packages=[{"package_id": package.package_id, "creative_assignments": [requested]}])
    if offered_placements:
        result.assert_wire_error(code, field="creative_assignments[].placement_ids")
    else:
        result.assert_wire_error(code, details={"product_id": product.product_id})
    assert env.query(CreativeAssignment, media_buy_id=buy.media_buy_id) == []
    assert env.adapter_update_changes() == []


def test_update_reports_each_unassignable_creative_and_its_status(booked):
    from tests.factories import CreativeFactory

    env, buy, packages = booked
    creatives = [
        CreativeFactory(tenant=buy.tenant, principal=buy.principal, status=status) for status in ("error", "rejected")
    ]
    env._commit_factory_data()
    result = _update(
        env, buy, packages=[{"package_id": packages[0].package_id, "creative_ids": [c.creative_id for c in creatives]}]
    )
    details = result.wire_error_details("INVALID_STATE")
    assert {p["subject_id"]: p["rejected_value"] for p in details["problems"]} == {
        c.creative_id: c.status for c in creatives
    }
    assert env.adapter_update_changes() == []


def test_review_defers_dispatch_and_returns_a_pollable_task_without_an_implementation_date(booked):
    env, buy, _ = booked
    env.require_mock_update_review(buy.media_buy_id)
    wire = _update(env, buy, paused=True).require_wire()
    assert wire["status"] == "submitted"
    assert wire.get("implementation_date") is None
    assert wire.get("affected_packages") is None
    step = env.get_one(WorkflowStep, step_id=wire["task_id"])
    assert step.request_data["paused"] is True
    assert env.adapter_update_changes() == []
    env.get_session().refresh(buy)
    assert (buy.status, buy.revision) == ("active", 7)


@pytest.mark.parametrize("change", ["pause", "empty-creative-assignment"])
def test_implementation_date_is_the_instant_of_this_update(booked, change):
    env, buy, packages = booked
    buy.updated_at = datetime(2020, 3, 1, tzinfo=UTC)
    env._commit_factory_data()
    changes = (
        {"paused": True}
        if change == "pause"
        else {"packages": [{"package_id": packages[0].package_id, "creative_ids": []}]}
    )
    before = datetime.now(UTC)
    wire = _update(env, buy, **changes).require_wire()
    after = datetime.now(UTC)
    assert wire["implementation_date"].endswith("Z")
    assert before <= datetime.fromisoformat(wire["implementation_date"]) <= after


def test_shortened_flight_checks_the_daily_spend_of_the_proposed_package_budget(booked):
    env, buy, packages = booked
    start = datetime.now(UTC).replace(microsecond=0)
    original_end = start + timedelta(days=30)
    buy.start_time, buy.end_time = start, original_end
    env.get_currency_limit("USD").max_daily_package_spend = Decimal("500")
    env._commit_factory_data()
    result = _update(
        env, buy, end_time=start + timedelta(days=2), packages=[{"package_id": packages[0].package_id, "budget": 5000}]
    )
    result.assert_wire_error("BUDGET_EXCEEDED")
    assert env.adapter_update_changes() == []
    env.get_session().refresh(buy)
    assert (buy.end_time, buy.revision) == (original_end, 7)


def test_campaign_pause_and_resume_dispatch_without_revalidating_untouched_budgets(booked):
    env, buy, _ = booked
    env.get_currency_limit("USD").max_daily_package_spend = Decimal("1")
    env._commit_factory_data()
    for paused in (True, False):
        assert _update(env, buy, paused=paused).require_wire()["status"] == "completed"
        env.get_session().refresh(buy)
        assert buy.is_paused is paused
    assert env.adapter_update_changes() == [
        {"kind": "pause", "package_id": None, "paused": True},
        {"kind": "pause", "package_id": None, "paused": False},
    ]


def test_a_foreign_buy_and_a_missing_buy_are_indistinguishable_on_the_wire(booked):
    env, buy, _ = booked
    _, other_principal = env.setup_party(env.tenant_id, "other-buyer")
    foreign = MediaBuyFactory(tenant=buy.tenant, principal=other_principal, status="active")
    env._commit_factory_data()
    for media_buy_id in ("missing-buy", foreign.media_buy_id):
        result = env.call_via(
            Transport.REST,
            req=UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key=fresh_idempotency_key(),
                media_buy_id=media_buy_id,
                paused=True,
            ),
        )
        result.assert_wire_error("MEDIA_BUY_NOT_FOUND", details={"media_buy_id": media_buy_id})
    assert env.adapter_update_changes() == []
