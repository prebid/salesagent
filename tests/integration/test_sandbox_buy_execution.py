"""Internal sandbox composition over real planners and persisted inputs.

This component is not wired into the public factory yet. Existing SDK-derived
sandbox.mdx Seller implementation/Protocol compliance grounding applies: real
validation precedes simulated execution, without ad-server effects. The internal
recording/hash contract itself is storyboard-ungraded. Durable state checks here
do not establish absence of SDK, decryption or database reads.
"""

from decimal import Decimal
from urllib.parse import urlsplit

import pytest

from src.adapters import get_adapter_class
from src.adapters.connection_config import decode_connection_config
from src.adapters.gam.buy_plan import GAMBuyPlan
from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_types import CreativePlan, CreativeTrafficSuccess, Plan, PlanRefusal, UpdatePlan
from src.core.database.models import AuditLog, Context, MediaBuy, WorkflowStep
from src.core.schemas.account import Account
from src.core.tenant_context import TenantContext
from src.core.traffic_carrier import creative_requires_upload
from tests.factories import AdapterConfigFactory, PrincipalFactory, TargetingFactory, TenantFactory
from tests.factories.adapter import (
    AssignmentToTrafficFactory,
    BuyToPlaceFactory,
    CreativeToTrafficFactory,
    FlightChangeFactory,
    GAMBuyToPlaceFactory,
    GAMPackageToPlaceFactory,
    Html5BundleRepresentationFactory,
    MediaBuyDeliveryInputsFactory,
    MediaRepresentationFactory,
    MockConnectionConfigFactory,
    PackageToPlaceFactory,
    ReportingPeriodFactory,
    TrafficSizeFactory,
)
from tests.factories.creative_asset import html5_zip_bundle
from tests.factories.mint import mint_id
from tests.harness.sandbox_buy import SandboxBuyEnv
from tests.helpers.account_seeding import seed_account_with_access

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def env(integration_db):
    with SandboxBuyEnv() as value:
        yield value


def _composition_inputs(
    env, key, document=None, *, tenant_fields=None, principal_mappings=None, simulator_document=None
):
    tenant = TenantFactory(ad_server=key, human_review_required=True, **(tenant_fields or {}))
    principal = PrincipalFactory(
        tenant=tenant, **({"platform_mappings": principal_mappings} if principal_mappings is not None else {})
    )
    return _adapters_for_owner(env, key, tenant, principal, document=document, simulator_document=simulator_document)


def _adapters_for_owner(env, key, tenant, principal, *, document=None, simulator_document=None):
    account = seed_account_with_access(tenant, principal, account_id=mint_id("account"), sandbox=True)
    env.get_session()
    tenant_context = TenantContext.load(tenant.tenant_id)
    assert tenant_context is not None
    identity = PrincipalFactory.make_account_identity(
        PrincipalFactory.make_identity(
            tenant_id=tenant.tenant_id,
            principal_id=principal.principal_id,
            tenant=tenant_context,
            platform_mappings=principal.platform_mappings,
        ),
        Account.model_validate(account, from_attributes=True),
    )
    row = AdapterConfigFactory(tenant=tenant, adapter_type=key, config_json=document or {})
    canonical, config = decode_connection_config(row.adapter_type, row.config_json, {})
    planner = get_adapter_class(canonical).from_connection_config(config, identity=identity)
    simulator_config = MockConnectionConfigFactory.build(**(simulator_document or {}))
    simulator = MockAdServer.from_connection_config(
        simulator_config, identity=identity, advertiser_id=account.account_id
    )
    return planner, simulator, account, mint_id("connection")


def _buy(account, connection_id, **overrides):
    return BuyToPlaceFactory.build(advertiser_id=account.account_id, connection_id=connection_id, **overrides)


@pytest.mark.parametrize(
    ("key", "targeting"),
    [
        ("kevel", {"device_type_any_of": ["mobile"]}),
        ("triton", {"device_type_any_of": ["mobile"], "media_type_any_of": ["audio"]}),
    ],
)
def test_real_supported_targeting_is_not_revalidated_as_mock(env, key, targeting):
    planner, simulator, account, connection_id = _composition_inputs(env, key)
    package = PackageToPlaceFactory.build(targeting_overlay=TargetingFactory.build(**targeting))
    buy = _buy(account, connection_id, packages=(package,))
    real_plan = planner.plan(buy)
    assert isinstance(real_plan, Plan)
    assert isinstance(simulator.plan(buy), PlanRefusal)

    from src.adapters.sandbox import SandboxAdapter

    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    plan = sandbox.plan(buy)
    assert plan.real_plan == real_plan
    placed = sandbox.execute(plan)
    recorded = env.recorded_buy(simulator, placed)
    assert placed.advertiser_id == account.account_id
    assert placed.connection_id == connection_id
    assert placed.media_buy_id == buy.media_buy_id
    assert set(placed.line_items) == {package.package_id}
    assert placed.line_items[package.package_id]
    assert recorded["buy"] == buy


def test_actual_mock_refusal_is_preserved_without_simulator_record(env):
    planner, simulator, account, connection_id = _composition_inputs(env, "mock")
    package = PackageToPlaceFactory.build(targeting_overlay=TargetingFactory.build(browser_any_of=["Chrome"]))
    buy = _buy(account, connection_id, packages=(package,))
    refusal = planner.plan(buy)
    assert isinstance(refusal, PlanRefusal)
    before = set(simulator._media_buys)

    from src.adapters.sandbox import SandboxAdapter

    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    assert sandbox.plan(buy) == refusal
    assert set(simulator._media_buys) == before


@pytest.mark.parametrize("package_count", [1, 2])
def test_native_plan_keeps_decimal_inputs_above_mock_limits(env, package_count):
    planner, simulator, account, connection_id = _composition_inputs(
        env, "google_ad_manager", {"network_code": "123456", "trafficker_id": "456", "network_time_zone": "UTC"}
    )
    exact = Decimal("1000000.000000000000000000000001")
    packages = tuple(GAMPackageToPlaceFactory.build(budget=exact, volume=307692308) for _ in range(package_count))
    total = exact if package_count == 1 else Decimal("2000000.000000000000000000000002")
    buy = GAMBuyToPlaceFactory.build(
        advertiser_id=account.account_id, connection_id=connection_id, total_budget=total, packages=packages
    )
    real_plan = planner.plan(buy)
    assert isinstance(real_plan, GAMBuyPlan)
    assert isinstance(simulator.plan(buy), PlanRefusal)

    from src.adapters.sandbox import SandboxAdapter

    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    plan = sandbox.plan(buy)
    approved_hash = plan.content_hash
    placed = sandbox.execute(plan)
    recorded = env.recorded_buy(simulator, placed)["buy"]
    assert recorded.total_budget == total
    assert type(recorded.total_budget) is Decimal
    assert recorded.packages == buy.packages
    assert all(package.budget == exact for package in recorded.packages)
    assert set(placed.line_items) == {package.package_id for package in buy.packages}
    assert plan.real_plan == real_plan
    assert plan.content_hash == approved_hash
    plan.real_plan.order["name"] = "Changed real decision"
    assert plan.content_hash != approved_hash
    assert recorded.total_budget == total
    original_domain = recorded.brand.domain
    buy.brand.domain = "later-buyer-mutation.example"
    assert recorded.brand.domain == original_domain


def test_same_po_does_not_overwrite_another_owned_simulation(env):
    placements = []
    records = []
    for _ in range(2):
        planner, simulator, account, connection_id = _composition_inputs(env, "mock")
        buy = _buy(account, connection_id, po_number="shared-po")
        assert isinstance(planner.plan(buy), Plan)

        from src.adapters.sandbox import SandboxAdapter

        sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
        placed = sandbox.execute(sandbox.plan(buy))
        placements.append(placed)
        records.append(env.recorded_buy(simulator, placed))
    assert placements[0].order_id != placements[1].order_id
    assert set(placements[0].line_items.values()).isdisjoint(placements[1].line_items.values())
    for placed, record in zip(placements, records, strict=True):
        assert placed.order_id.startswith("SIM_")
        assert record["buy"].advertiser_id == placed.advertiser_id
        assert record["buy"].connection_id == placed.connection_id
        assert record["scope"][1:] == (placed.advertiser_id, placed.connection_id)
        assert all(line_id.startswith("SIM_") for values in placed.line_items.values() for line_id in values)


@pytest.mark.parametrize("key", ["mock", "google_ad_manager"])
def test_plan_hash_binds_buy_and_hidden_creative_inputs(env, key):
    document = (
        {"network_code": "123456", "trafficker_id": "456", "network_time_zone": "UTC"}
        if key == "google_ad_manager"
        else {}
    )
    planner, simulator, account, connection_id = _composition_inputs(env, key, document)
    from src.adapters.sandbox import SandboxAdapter

    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    plans = []
    package_factory = GAMPackageToPlaceFactory if key == "google_ad_manager" else PackageToPlaceFactory
    buy_factory = GAMBuyToPlaceFactory if key == "google_ad_manager" else BuyToPlaceFactory
    for bundle, requires_upload in ((b"one", True), (b"two", True), (b"one", False)):
        creative = CreativeToTrafficFactory.build(
            creative_id="same-creative",
            format_kind="html5",
            representation=Html5BundleRepresentationFactory.build(
                bundle=html5_zip_bundle(content=b"<html>" + bundle + b"</html>")
            ),
            requires_upload=requires_upload,
        )
        package = package_factory.build(package_id="same-package", creatives=(creative,))
        buy = buy_factory.build(advertiser_id=account.account_id, connection_id=connection_id, packages=(package,))
        assert isinstance(planner.plan(buy), Plan)
        plans.append(sandbox.plan(buy))
    assert len({plan.content_hash for plan in plans}) == 3
    plan = plans[0]
    before = plan.content_hash
    plan.buy.brand.domain = "changed.example"
    assert plan.content_hash != before


def test_real_vendor_origin_is_reachable_but_sandbox_buy_does_not_call_it(env):
    env.origin.respond_with(body=b'{"id":"origin-object"}')
    document = {"base_url": env.origin.base_url, "auth_token": "test-token"}
    planner, simulator, account, connection_id = _composition_inputs(env, "triton", document)
    buy = _buy(account, connection_id)
    assert isinstance(planner.plan(buy), Plan)
    from src.adapters.sandbox import SandboxAdapter

    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    placed = sandbox.execute(sandbox.plan(buy))
    env.recorded_buy(simulator, placed)
    assert env.origin.hits == 0

    # Triton's typed live connector is explicitly unavailable (#2539). Its
    # existing Mapping compatibility path still makes real campaign/flight
    # requests; calibrate the SAME origin through that normal production path.
    tenant = TenantFactory(ad_server="triton")
    principal = PrincipalFactory(tenant=tenant, platform_mappings={"triton": {"advertiser_id": "live-advertiser"}})
    seed_account_with_access(tenant, principal, account_id=mint_id("account"), sandbox=False)
    row = AdapterConfigFactory(tenant=tenant, adapter_type="triton", config_json=document)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=principal.principal_id,
        platform_mappings=principal.platform_mappings,
    )
    live = get_adapter_class("triton")(config=row.config_json, principal=identity.principal, tenant_id=tenant.tenant_id)
    live_buy = BuyToPlaceFactory.build(advertiser_id=live.advertiser_id)
    accepted = live.plan(live_buy)
    assert isinstance(accepted, Plan)
    live.execute(accepted)
    assert env.origin.hits == 2
    assert [urlsplit(request.path).path for request in env.origin.requests] == ["/campaigns", "/flights"]
    assert env.origin.requests[0].json()["advertiserId"] == "live-advertiser"


@pytest.mark.parametrize("mode", ["immediate", "async"])
def test_configured_naming_and_hitl_do_not_run_in_typed_simulation(env, mode):
    planner, simulator, account, connection_id = _composition_inputs(
        env,
        "mock",
        simulator_document={"delivery_simulation": {"enabled": True}},
        tenant_fields={
            "order_name_template": "{auto_name}",
            "ai_config": {"provider": "google", "model": "gemini-2.0-flash", "api_key": "test-key"},
        },
        principal_mappings={
            "mock": {
                "advertiser_id": "legacy-advertiser",
                "hitl_config": {
                    "enabled": mode == "async",
                    "mode": mode,
                    "async_settings": {
                        "auto_complete": False,
                        "webhook_url": env.webhook_url,
                    },
                },
            }
        },
    )
    buy = _buy(account, connection_id)
    assert isinstance(planner.plan(buy), Plan)
    from src.adapters.sandbox import SandboxAdapter

    before = _durable_effects(env, simulator.tenant_id)
    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    placed = sandbox.execute(sandbox.plan(buy))
    recorded = env.recorded_buy(simulator, placed)
    assert _durable_effects(env, simulator.tenant_id) == before
    assert env.origin.hits == 0
    from src.services.delivery_simulator import delivery_simulator

    assert not delivery_simulator._active_simulations.contains(placed.order_id)
    assert recorded["buy"] == buy


def test_real_mock_execution_reaches_external_naming_and_durable_audit(env):
    planner, simulator, account, connection_id = _composition_inputs(
        env,
        "mock",
        tenant_fields={
            "order_name_template": "{auto_name}",
            "ai_config": {"provider": "google", "model": "gemini-2.0-flash", "api_key": "test-key"},
        },
    )
    buy = _buy(account, connection_id, po_number=mint_id("control"))
    accepted = simulator.plan(buy)
    assert isinstance(accepted, Plan)
    before = _durable_effects(env, simulator.tenant_id)
    placed = simulator.execute(accepted)
    recorded = env.recorded_buy(simulator, placed)
    assert [urlsplit(request.path).path for request in env.origin.requests] == [
        "/v1/models/gemini-2.0-flash:generateContent"
    ]
    assert recorded["name"] == "External naming control"
    assert _durable_effects(env, simulator.tenant_id) != before


def _durable_effects(env, tenant_id):
    contexts = env.query(Context, tenant_id=tenant_id)
    return (
        tuple(sorted(row.media_buy_id for row in env.query(MediaBuy, tenant_id=tenant_id))),
        tuple(sorted(row.log_id for row in env.query(AuditLog, tenant_id=tenant_id))),
        tuple(
            sorted(
                (
                    context.context_id,
                    tuple(sorted(step.step_id for step in env.query(WorkflowStep, context_id=context.context_id))),
                )
                for context in contexts
            )
        ),
    )


def test_flight_expiring_after_acceptance_refuses_before_simulator_record(env):
    from datetime import UTC, datetime

    from freezegun import freeze_time

    from src.core.exceptions import AdCPValidationError

    planner, simulator, account, connection_id = _composition_inputs(env, "mock")
    buy = _buy(account, connection_id, end_time=datetime(2030, 1, 2, tzinfo=UTC))
    with freeze_time("2030-01-01"):
        assert isinstance(planner.plan(buy), Plan)
        from src.adapters.sandbox import SandboxAdapter

        sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
        accepted = sandbox.plan(buy)
    before = set(simulator._media_buys)
    with freeze_time("2030-01-03"), pytest.raises(AdCPValidationError) as error:
        sandbox.execute(accepted)
    assert error.value.field == "end_time"
    assert set(simulator._media_buys) == before
    assert env.origin.hits == 0


@pytest.mark.parametrize(
    "pattern",
    [None, (), ((0, ()),), ((1, ((300, 250),)), (0, ((728, 90),)), (1, ((970, 250),)))],
    ids=["unknown", "zero-lines", "known-empty-slots", "ordered-multiple-lines"],
)
def test_recording_entrypoint_preserves_supplied_line_projection(env, pattern):
    """The typed recorder's detached-input contract; native hook coverage is separate."""
    planner, simulator, account, connection_id = _composition_inputs(env, "mock")
    packages = (PackageToPlaceFactory.build(), PackageToPlaceFactory.build())
    buy = _buy(account, connection_id, packages=packages, total_budget=Decimal("65.00"))
    assert isinstance(planner.plan(buy), Plan)
    projection = (
        None
        if pattern is None
        else tuple(
            (packages[index].package_id, tuple(TrafficSizeFactory.build(width=w, height=h) for w, h in sizes))
            for index, sizes in pattern
        )
    )

    placed = simulator.execute_validated_simulation(buy, planned_line_sizes=projection)
    recorded = env.recorded_buy(simulator, placed)
    assert recorded["placement"] == placed

    assert recorded["buy"] == buy
    assert set(placed.line_items) == {package.package_id for package in packages}
    if projection is None:
        assert all(len(ids) == 1 for ids in placed.line_items.values())
        assert placed.line_item_creative_sizes is None
    else:
        expected = {
            package.package_id: tuple(sizes for key, sizes in projection if key == package.package_id)
            for package in packages
        }
        assert {key: len(ids) for key, ids in placed.line_items.items()} == {
            key: len(sizes) for key, sizes in expected.items()
        }
        assert placed.line_item_creative_sizes is not None
        assert {
            key: tuple(placed.line_item_creative_sizes[line_id] for line_id in ids)
            for key, ids in placed.line_items.items()
        } == expected
        assert set(placed.line_item_creative_sizes) == {
            line_id for ids in placed.line_items.values() for line_id in ids
        }


def _booked_sandbox(env, key="mock"):
    from src.adapters.sandbox import SandboxAdapter

    planner, simulator, account, connection_id = _composition_inputs(env, key)
    buy = _buy(account, connection_id)
    assert isinstance(planner.plan(buy), Plan)
    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    placed = sandbox.execute(sandbox.plan(buy))
    env.recorded_buy(simulator, placed)
    return sandbox, planner, simulator, buy, placed


def test_accepted_update_is_acknowledged_without_rewriting_core_owned_state(env):
    sandbox, planner, simulator, buy, placed = _booked_sandbox(env)
    changes = (FlightChangeFactory.build(),)
    decision = planner.plan_update(placed, changes)
    assert isinstance(decision, UpdatePlan)
    before = _durable_effects(env, simulator.tenant_id)
    original = env.recorded_buy(simulator, placed)["buy"]

    accepted = sandbox.plan_update(placed, changes)
    assert accepted.real_plan == decision
    assert sandbox.execute_update(accepted) == placed
    assert _durable_effects(env, simulator.tenant_id) == before
    assert env.recorded_buy(simulator, placed)["buy"] == original == buy
    assert env.origin.hits == 0


def test_real_update_refusal_is_preserved_instead_of_using_mock_support(env):
    sandbox, planner, simulator, buy, placed = _booked_sandbox(env, "kevel")
    changes = (FlightChangeFactory.build(),)
    refusal = planner.plan_update(placed, changes)
    assert isinstance(refusal, PlanRefusal)
    # Mock supports flight updates; substituting its support table would accept.
    assert isinstance(simulator.plan_update(placed, changes), UpdatePlan)
    before = _durable_effects(env, simulator.tenant_id)

    assert sandbox.plan_update(placed, changes) == refusal
    assert _durable_effects(env, simulator.tenant_id) == before


@pytest.mark.parametrize(
    ("key", "kind", "asset_type"),
    [("mock", "image", "image"), ("kevel", "image", "image"), ("triton", "audio_hosted", "audio")],
)
def test_accepted_creative_assignments_produce_scoped_simulator_receipts(env, key, kind, asset_type):
    sandbox, planner, simulator, buy, placed = _booked_sandbox(env, key)
    creative = CreativeToTrafficFactory.build(
        format_kind=kind, representation=MediaRepresentationFactory.build(asset_type=asset_type)
    )
    assignments = (AssignmentToTrafficFactory.build(package_id=buy.packages[0].package_id, creative=creative),)
    decision = planner.plan_creatives(placed, assignments)
    assert isinstance(decision, CreativePlan)
    before = _durable_effects(env, simulator.tenant_id)

    accepted = sandbox.plan_creatives(placed, assignments)
    assert accepted.real_plan == decision
    (result,) = sandbox.execute_creatives(accepted)
    assert result.package_id == assignments[0].package_id
    assert result.creative_id == creative.creative_id
    assert isinstance(result.outcome, CreativeTrafficSuccess)
    assert result.outcome.platform_creatives
    assert all(value.platform_creative_id.startswith("SIM_") for value in result.outcome.platform_creatives)
    assert _durable_effects(env, simulator.tenant_id) == before
    assert env.origin.hits == 0
    assert env.recorded_buy(simulator, placed)["creatives"] == [creative]


def test_real_creative_refusal_is_preserved_instead_of_mock_acceptance(env):
    sandbox, planner, simulator, buy, placed = _booked_sandbox(env, "triton")
    assignment = AssignmentToTrafficFactory.build(
        package_id=buy.packages[0].package_id, creative=CreativeToTrafficFactory.build()
    )
    refusal = planner.plan_creatives(placed, (assignment,))
    assert isinstance(refusal, PlanRefusal)
    assert isinstance(simulator.plan_creatives(placed, (assignment,)), CreativePlan)

    assert sandbox.plan_creatives(placed, (assignment,)) == refusal
    assert env.recorded_buy(simulator, placed)["creatives"] == []


def test_reuse_and_hold_keep_the_existing_simulator_reference_without_new_upload(env):
    sandbox, planner, simulator, buy, placed = _booked_sandbox(env)
    creative = CreativeToTrafficFactory.build()
    assignment = AssignmentToTrafficFactory.build(package_id=buy.packages[0].package_id, creative=creative)
    assert isinstance(planner.plan_creatives(placed, (assignment,)), CreativePlan)
    (first,) = sandbox.execute_creatives(sandbox.plan_creatives(placed, (assignment,)))
    assert isinstance(first.outcome, CreativeTrafficSuccess)
    references = first.outcome.platform_creatives
    assert len(references) == 1
    recorded = list(env.recorded_buy(simulator, placed)["creatives"])
    reused = CreativeToTrafficFactory.build(
        creative_id=creative.creative_id,
        requires_upload=creative_requires_upload(references[0].platform_creative_id, references[0].outdated),
    )
    assert reused.requires_upload is False
    for serving in (True, False):
        assignment = AssignmentToTrafficFactory.build(
            package_id=buy.packages[0].package_id,
            creative=reused,
            platform_creatives=references,
            serving=serving,
        )
        assert isinstance(planner.plan_creatives(placed, (assignment,)), CreativePlan)
        (result,) = sandbox.execute_creatives(sandbox.plan_creatives(placed, (assignment,)))
        assert isinstance(result.outcome, CreativeTrafficSuccess)
        assert result.outcome.platform_creatives == references
        assert env.recorded_buy(simulator, placed)["creatives"] == recorded
    assert env.origin.hits == 0


def test_reporting_uses_exact_recorded_inputs_with_a_fresh_normal_simulator(env):
    from freezegun import freeze_time

    from src.adapters.sandbox import SandboxAdapter

    planner, simulator, account, connection_id = _composition_inputs(env, "mock")
    buy = _buy(
        account,
        connection_id,
        currency="EUR",
        packages=(PackageToPlaceFactory.build(pricing__option__currency="EUR"),),
        start_time=ReportingPeriodFactory.build().start,
        end_time=ReportingPeriodFactory.build().end,
    )
    assert buy.packages[0].pricing.option.currency == buy.currency == "EUR"
    assert isinstance(planner.plan(buy), Plan)
    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    with freeze_time("2030-01-01"):
        placed = sandbox.execute(sandbox.plan(buy))
    recorded = env.recorded_buy(simulator, placed)
    fresh = MockAdServer(
        simulator.connection_config,
        simulator.principal,
        tenant_id=simulator.tenant_id,
        advertiser_id=account.account_id,
        tenant_ai_config=simulator._tenant_ai_config,
        order_name_template=simulator._order_name_template,
    )
    sandbox = SandboxAdapter(planner, fresh, connection_id=connection_id)
    inputs = MediaBuyDeliveryInputsFactory.build(
        currency=buy.currency,
        package_line_item_ids=tuple((key, line) for key, lines in placed.line_items.items() for line in lines),
    )
    before = _durable_effects(env, simulator.tenant_id)

    with freeze_time("2030-01-02"):
        response = sandbox.report(placed, ReportingPeriodFactory.build(), delivery_inputs=inputs)

    assert response.media_buy_id == placed.order_id
    assert response.currency == "EUR"
    assert response.totals.impressions > 0
    assert response.totals.spend > 0
    assert {value.package_id for value in response.by_package} == set(placed.line_items)
    assert recorded["buy"] == buy
    assert recorded["total_budget"] == buy.total_budget
    assert isinstance(recorded["total_budget"], Decimal)
    assert _durable_effects(env, simulator.tenant_id) == before
    assert env.origin.hits == 0


def test_snapshots_keep_two_accounts_with_the_same_po_separate(env):
    first, _, sim_a, buy_a, placed_a = _booked_sandbox(env)
    second, _, sim_b, buy_b, placed_b = _booked_sandbox(env)
    assert buy_a.po_number == buy_b.po_number
    assert placed_a.order_id != placed_b.order_id
    before_a = _durable_effects(env, sim_a.tenant_id)
    before_b = _durable_effects(env, sim_b.tenant_id)

    snapshots_a = first.snapshot((placed_a,), cached_stats=())
    snapshots_b = second.snapshot((placed_b,), cached_stats=())

    assert set(snapshots_a) == {placed_a.order_id}
    assert set(snapshots_b) == {placed_b.order_id}
    for placed, snapshots in ((placed_a, snapshots_a), (placed_b, snapshots_b)):
        assert set(snapshots[placed.order_id]) == set(placed.line_items)
        assert all(value is not None for value in snapshots[placed.order_id].values())
    assert _durable_effects(env, sim_a.tenant_id) == before_a
    assert _durable_effects(env, sim_b.tenant_id) == before_b
    assert env.origin.hits == 0


@pytest.mark.parametrize("operation", ["report", "snapshot"])
def test_caller_supplied_reporting_facts_are_required(env, operation):
    from src.core.exceptions import AdCPConfigurationError

    sandbox, _, _, _, placed = _booked_sandbox(env)
    with pytest.raises(AdCPConfigurationError) as error:
        if operation == "report":
            sandbox.report(placed, ReportingPeriodFactory.build())
        else:
            sandbox.snapshot((placed,))
    assert error.value.field == ("delivery_inputs" if operation == "report" else "cached_stats")


@pytest.mark.parametrize(
    "operation", ["saved_report", "unseeded_report", "package_budget_report", "foreign_owner", "snapshot"]
)
def test_scoped_persisted_buy_remains_readable_without_a_process_local_order(env, operation):
    from src.adapters.sandbox import SandboxAdapter
    from src.core.adapter_types import Placement
    from src.core.database.repositories.uow import MediaBuyUoW
    from src.core.exceptions import AdCPMediaBuyNotFoundError
    from tests.factories import MediaBuyFactory
    from tests.factories.delivery_simulation import DeliverySimulationConfigFactory

    tenant = TenantFactory(ad_server="mock")
    principal = PrincipalFactory(tenant=tenant)
    planner, simulator, account, connection_id = _adapters_for_owner(env, "mock", tenant, principal)
    period = ReportingPeriodFactory.build()
    row = MediaBuyFactory(
        tenant=tenant,
        principal=principal,
        account_id=account.account_id,
        **({"budget": None} if operation == "package_budget_report" else {}),
        start_time=period.start,
        end_time=period.end,
    )
    if operation in {"saved_report", "foreign_owner"}:
        DeliverySimulationConfigFactory(tenant=tenant, media_buy_id=row.media_buy_id)
    sandbox = SandboxAdapter(planner, simulator, connection_id=connection_id)
    with MediaBuyUoW(tenant.tenant_id) as uow:
        repo = uow.media_buys
        (stored,) = repo.get_by_principal(
            principal.principal_id, media_buy_ids=[row.media_buy_id], account_id=account.account_id
        )
        packages = repo.get_packages(stored.media_buy_id)
        assert packages
        inputs = repo.delivery_inputs(stored, packages, include_simulation=True)
        placed = Placement(
            connection_id=connection_id,
            advertiser_id=stored.account_id,
            media_buy_id=stored.media_buy_id,
            order_id=stored.media_buy_id,
            line_items={
                package.package_id: tuple(
                    line for key, line in inputs.package_line_item_ids if key == package.package_id
                )
                for package in packages
            },
        )
        booked_budget = stored.budget if stored.budget is not None else sum(package.budget for package in packages)
        cached = repo.snapshot_stats([line for _, line in inputs.package_line_item_ids])

    assert placed.order_id not in simulator._media_buys
    if operation == "snapshot":
        assert sandbox.snapshot([placed], cached_stats=cached) == {placed.order_id: dict.fromkeys(placed.line_items)}
    elif operation == "foreign_owner":
        other_planner, other_simulator, other_account, other_connection = _adapters_for_owner(
            env, "mock", tenant, principal
        )
        other = SandboxAdapter(other_planner, other_simulator, connection_id=other_connection)
        foreign = placed.model_copy(
            update={"advertiser_id": other_account.account_id, "connection_id": other_connection}
        )
        # Both selected classes and placement now match the other account. The
        # first account's actual persisted measurement still cannot authorize a read.
        with pytest.raises(AdCPMediaBuyNotFoundError):
            other.report(foreign, period, delivery_inputs=inputs)
        with pytest.raises(AdCPMediaBuyNotFoundError):
            other.get_media_buy_delivery(placed.media_buy_id, period, period.end, delivery_inputs=inputs)
        warm = other.execute(other.plan(_buy(other_account, other_connection)))
        env.recorded_buy(other_simulator, warm)
        with pytest.raises(AdCPMediaBuyNotFoundError):
            other.report(warm, period, delivery_inputs=inputs)
    else:
        from freezegun import freeze_time

        as_of = period.start + (period.end - period.start) / 2
        with freeze_time(as_of):
            reports = (
                sandbox.report(placed, period, delivery_inputs=inputs),
                sandbox.get_media_buy_delivery(placed.media_buy_id, period, as_of, delivery_inputs=inputs),
            )
        for response in reports:
            if operation == "saved_report":
                assert inputs.simulated_response is not None
                assert response == inputs.simulated_response
            else:
                assert response.media_buy_id == placed.order_id
                assert response.currency == inputs.currency
                assert 0 < response.totals.spend <= float(booked_budget)
                assert response.totals.impressions > 0
                assert {package.package_id for package in response.by_package} == set(placed.line_items)
    assert placed.order_id not in simulator._media_buys
    assert env.origin.hits == 0
