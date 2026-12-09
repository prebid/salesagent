"""The new internal plan/execute contract has no production wire caller yet.

These are representable detached buys and normal typed adapters over real PostgreSQL,
audit, naming and workflow collaborators. Public create date/targeting BDD remains
separate: core resolves dates first, and sandbox dispatch currently bypasses vendor
planners. No wire conformance or blanket absence of reads/SDK/crypto is claimed here.

Spec grounding: installed adcp 9.3.0 reports 3.2.7. Written sandbox.mdx, Seller
implementation / Protocol compliance, requires normal validation before effects;
create_media_buy.mdx, Compatibility transaction boundary, requires validation before
booking. Internal planner purity itself is a local RFC contract, storyboard-ungraded.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from src.adapters.base import LegacyAdServerAdapter, LegacyPlan
from src.adapters.kevel import Kevel, KevelConnectionConfig
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.adapters.triton_digital import TritonConnectionConfig, TritonDigital
from src.core.adapter_types import ConnectionConfig, NoProductConfig, PlanRefusal
from src.core.exceptions import AdCPValidationError
from src.core.schemas import Targeting
from tests.factories import FrequencyCapFactory
from tests.factories.adapter import PackageToPlaceFactory
from tests.harness.adapter_plan import PlanIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

BEFORE = datetime(2099, 1, 1, 12, tzinfo=UTC)
END = BEFORE + timedelta(hours=1)
AFTER = END + timedelta(minutes=1)


@pytest.fixture
def plan_env(integration_db):
    with PlanIntegrationEnv() as env:
        yield env


@pytest.mark.parametrize(
    ("adapter_class", "config", "targeting"),
    [
        pytest.param(MockAdServer, MockConnectionConfig(), {"device_type_any_of": ["desktop"]}, id="mock-device"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"device_platform": ["android"]}, id="mock-platform"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"os_any_of": ["Android"]}, id="mock-os"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"browser_any_of": ["Chrome"]}, id="mock-browser"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"content_cat_any_of": ["IAB1"]}, id="mock-content"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"keywords_any_of": ["travel"]}, id="mock-keyword"),
        pytest.param(Kevel, KevelConnectionConfig(), {"device_type_any_of": ["ctv"]}, id="kevel-device"),
        pytest.param(Kevel, KevelConnectionConfig(), {"media_type_any_of": ["video"]}, id="kevel-media"),
        pytest.param(Kevel, KevelConnectionConfig(), {"audiences_any_of": ["sports"]}, id="kevel-userdb-disabled"),
        pytest.param(
            Kevel,
            KevelConnectionConfig(),
            {"frequency_cap": FrequencyCapFactory.build()},
            id="kevel-cap-disabled",
        ),
        pytest.param(TritonDigital, TritonConnectionConfig(), {"device_type_any_of": ["tablet"]}, id="triton-device"),
        pytest.param(TritonDigital, TritonConnectionConfig(), {"media_type_any_of": ["display"]}, id="triton-media"),
        pytest.param(TritonDigital, TritonConnectionConfig(), {"content_cat_any_of": ["IAB1"]}, id="triton-content"),
        pytest.param(TritonDigital, TritonConnectionConfig(), {"browser_any_of": ["Chrome"]}, id="triton-browser"),
    ],
)
def test_real_planner_refuses_existing_unsupported_targeting(
    plan_env: PlanIntegrationEnv,
    adapter_class: type[LegacyAdServerAdapter[NoProductConfig]],
    config: ConnectionConfig,
    targeting: dict,
) -> None:
    adapter = plan_env.setup_adapter(adapter_class, config)
    package = PackageToPlaceFactory.build(targeting_overlay=Targeting(**targeting))
    buy = plan_env.buy(packages=(package,))
    before = plan_env.state()

    result = adapter.plan(buy)

    assert plan_env.state() == before
    assert isinstance(result, PlanRefusal)
    assert {problem.code for problem in result.problems} == {"UNSUPPORTED_FEATURE"}

    if adapter_class is MockAdServer:
        (problem,) = result.problems
        ((capability, requested),) = targeting.items()
        assert problem.capability == capability
        # Mock refuses Android's derived mobile and tablet form factors under its original capability name.
        assert problem.rejected_value == (["mobile", "tablet"] if capability == "device_platform" else requested)


@pytest.mark.parametrize(
    ("adapter_class", "config", "targeting"),
    [
        pytest.param(MockAdServer, MockConnectionConfig(), {}, id="mock-default"),
        pytest.param(MockAdServer, MockConnectionConfig(), {"geo_countries": ["US"]}, id="mock-geo"),
        pytest.param(
            Kevel,
            KevelConnectionConfig(userdb_enabled=True, frequency_capping_enabled=True),
            {
                "device_type_any_of": ["mobile"],
                "media_type_any_of": ["display"],
                "audiences_any_of": ["sports"],
                "frequency_cap": FrequencyCapFactory.build(),
            },
            id="kevel-enabled-features",
        ),
        pytest.param(
            TritonDigital,
            TritonConnectionConfig(),
            {"device_type_any_of": ["mobile"], "media_type_any_of": ["audio"]},
            id="triton-audio-plan-not-live-booking",
        ),
    ],
)
def test_supported_real_planner_retains_input_without_recording_effects(
    plan_env: PlanIntegrationEnv,
    adapter_class: type[LegacyAdServerAdapter[NoProductConfig]],
    config: ConnectionConfig,
    targeting: dict,
) -> None:
    adapter = plan_env.setup_adapter(adapter_class, config)
    package = PackageToPlaceFactory.build(targeting_overlay=Targeting(**targeting))
    buy = plan_env.buy(packages=(package,))
    before = plan_env.state()

    result = adapter.plan(buy)

    assert isinstance(result, LegacyPlan)
    assert result.buy == buy
    assert plan_env.state() == before


@pytest.mark.parametrize("start", ["asap", BEFORE + timedelta(minutes=5)], ids=["asap", "explicit-start"])
def test_identical_mock_plan_is_independent_of_wall_clock(plan_env: PlanIntegrationEnv, start) -> None:
    adapter = plan_env.setup_adapter(MockAdServer, MockConnectionConfig())
    buy = plan_env.buy(start_time=start, end_time=END)
    before = plan_env.state()

    with freeze_time(BEFORE):
        first = adapter.plan(buy)
    with freeze_time(AFTER):
        second = adapter.plan(buy)

    assert plan_env.state() == before
    assert isinstance(first, LegacyPlan)
    assert isinstance(second, LegacyPlan)
    assert second == first
    assert second.content_hash == first.content_hash


@pytest.mark.parametrize("mode", ["immediate", "sync", "async"])
@pytest.mark.parametrize("entry", ["typed", "legacy"])
def test_expired_mock_execution_refuses_before_recording_effects(plan_env: PlanIntegrationEnv, mode, entry) -> None:
    adapter = plan_env.setup_adapter(MockAdServer, MockConnectionConfig(), mode=mode)
    buy = plan_env.buy(start_time=BEFORE, end_time=END)
    with freeze_time(BEFORE):
        plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    before = plan_env.state()

    with freeze_time(AFTER), pytest.raises(AdCPValidationError) as refusal:
        if entry == "typed":
            adapter.execute(plan)
        else:
            plan_env.create_legacy(adapter, buy)

    assert refusal.value.error_code == "VALIDATION_ERROR"
    assert refusal.value.field == "end_time"
    assert plan_env.state() == before


@pytest.mark.parametrize("mode", ["immediate", "sync"])
def test_supported_mock_execute_installs_real_record_and_committed_audit(plan_env: PlanIntegrationEnv, mode) -> None:
    adapter = plan_env.setup_adapter(
        MockAdServer,
        MockConnectionConfig(delivery_simulation={"enabled": False}),
        mode=mode,
    )
    buy = plan_env.buy(start_time=BEFORE, end_time=END)
    before = plan_env.state()
    with freeze_time(BEFORE):
        plan = adapter.plan(buy)
        assert isinstance(plan, LegacyPlan)
        placed = adapter.execute(plan)

    assert (placed.media_buy_id, placed.connection_id, placed.advertiser_id) == (
        buy.media_buy_id,
        buy.connection_id,
        buy.advertiser_id,
    )
    assert placed.order_id == plan_env.mock_order_id
    assert MockAdServer._media_buys[placed.order_id]["total_budget"] == 32.5
    receipts = plan_env.get_audit_logs("create_media_buy")
    assert len(receipts) == 1
    assert receipts[0].details["media_buy_id"] == placed.order_id
    after = plan_env.state()
    assert after[:3] == before[:3]
    assert after[3] != before[3]
    assert after[4] is True


def test_supported_async_mock_creates_actual_pending_workflow(plan_env: PlanIntegrationEnv) -> None:
    adapter = plan_env.setup_adapter(MockAdServer, MockConnectionConfig(), mode="async")
    buy = plan_env.buy(start_time=BEFORE, end_time=END)
    assert plan_env.get_workflow_steps() == []

    with freeze_time(BEFORE):
        result = plan_env.create_legacy(adapter, buy)

    (step,) = plan_env.get_workflow_steps()
    assert (step.tool_name, step.status, step.owner) == ("create_media_buy", "pending", "mock_adapter")
    assert result.packages == []
    assert plan_env.mock_order_id not in MockAdServer._media_buys


def test_mock_sync_delay_cannot_book_after_the_flight_expires(plan_env: PlanIntegrationEnv) -> None:
    adapter = plan_env.setup_adapter(MockAdServer, MockConnectionConfig(), mode="sync", delay_ms=2000)
    buy = plan_env.buy(start_time=BEFORE, end_time=BEFORE + timedelta(seconds=1))
    plan = adapter.plan(buy)
    assert isinstance(plan, LegacyPlan)
    before = plan_env.state()

    # This replaces only elapsed waiting, not approval or a production validation gate.
    with freeze_time(BEFORE) as clock, patch("time.sleep", side_effect=clock.tick):
        with pytest.raises(AdCPValidationError) as refusal:
            adapter.execute(plan)

    assert refusal.value.error_code == "VALIDATION_ERROR"
    assert refusal.value.field == "end_time"
    assert plan_env.state() == before
