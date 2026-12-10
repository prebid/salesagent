"""The simulator implements native vendor transaction ownership without DB writes.

This is the executor's private journal handoff, which has no wire surface. Buyer
booking/refusal and seller durable receipts remain the existing BDD obligations.
"""

from datetime import UTC, datetime, timedelta

import pytest

from src.adapters.mock_ad_server import MockAdServer, MockProductConfig
from src.core.adapter_transaction import vendor_transaction
from src.core.adapter_types import PlanRefusal
from tests.factories import PrincipalFactory, ProductFactory, TenantFactory
from tests.harness.gam_native import NativeAdapterEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def native_booking(integration_db):
    with NativeAdapterEnv() as env:
        product = ProductFactory(tenant=TenantFactory(), implementation_config={})
        buy = env.buy_for_product(product, config_class=MockProductConfig)
        buy = buy.model_copy(update={"media_buy_id": product.product_id})
        identity = PrincipalFactory.make_identity()
        adapter = MockAdServer(
            {},
            identity.principal,
            tenant_id=identity.tenant_id,
            order_name_template=None,
            tenant_ai_config=identity.tenant.ai_config,
        )
        adapter.connection_id = buy.connection_id
        yield adapter, buy


def test_mock_booking_rollback_releases_owned_state_and_retry_is_idempotent(native_booking):
    adapter, buy = native_booking
    plan = adapter.plan(buy)
    assert not isinstance(plan, PlanRefusal), plan
    with pytest.raises(RuntimeError, match="seller persistence refused"):
        with vendor_transaction():
            adapter.execute(plan)
            raise RuntimeError("seller persistence refused")
    changed = buy.model_copy(update={"po_number": "replacement after rollback"})
    new_plan = adapter.plan(changed)
    placed = adapter.execute(new_plan)
    assert adapter.execute(new_plan) == placed
    assert set(placed.line_items) == {package.package_id for package in buy.packages}


def test_native_mock_first_booking_and_replay_keep_accepted_two_day_deadline(native_booking):
    adapter, buy = native_booking
    plan = adapter.plan(buy)
    before = datetime.now(UTC) + timedelta(days=2)
    placed = adapter.execute(plan)
    after = datetime.now(UTC) + timedelta(days=2)
    assert placed.creative_deadline is not None
    assert before <= placed.creative_deadline <= after
    assert adapter.execute(plan).creative_deadline == placed.creative_deadline


def test_native_mock_catalogue_keeps_builtin_placement_and_ad_unit_identities(native_booking):
    adapter, _ = native_booking
    entries = {(row.kind, row.object_id): row.name for row in adapter.sync_catalog()}
    assert {identity: name for (kind, identity), name in entries.items() if kind == "placement"} == {
        "homepage_top": "Homepage Top Banner",
        "homepage_sidebar": "Homepage Sidebar",
        "article_inline": "Article Inline",
        "article_sidebar_sticky": "Article Sidebar Sticky",
        "category_top": "Category Page Banner",
        "mobile_interstitial": "Mobile Interstitial",
        "video_preroll": "Video Pre-roll",
    }
    assert {identity: name for (kind, identity), name in entries.items() if kind == "ad_unit"} == {
        "/": "Homepage",
        "/article/*": "Article Pages",
        "/category/*": "Category Pages",
        "/video/*": "Video Pages",
        "/sports": "Sports Section",
        "/business": "Business Section",
        "/technology": "Tech Section",
    }


def test_native_mock_accepts_booking_without_vendor_inventory_targeting(native_booking):
    adapter, buy = native_booking
    plan = adapter.plan(buy)
    assert not isinstance(plan, PlanRefusal), plan
    assert adapter.execute(plan).media_buy_id == buy.media_buy_id


@pytest.mark.parametrize("outcome", ["commit", "preview", "rollback", "disabled"])
def test_delivery_simulator_starts_only_after_committed_enabled_booking(integration_db, outcome):
    """The worker reads the seller's committed buy and never outlives a refused booking."""
    from contextlib import nullcontext

    from src.core.database.repositories.uow import MediaBuyUoW
    from src.core.helpers.adapter_helpers import decode_connection_config, get_adapter
    from src.core.tools._adapter_booking import execute_bookings
    from src.services.delivery_simulator import delivery_simulator
    from tests.factories import AdapterConfigFactory, MediaBuyFactory, MediaPackageFactory

    with NativeAdapterEnv() as env:
        tenant, principal = env.setup_default_data()
        connection = AdapterConfigFactory(tenant=tenant)
        product = ProductFactory(
            tenant=tenant, implementation_config={"delivery_simulation": {"enabled": outcome != "disabled"}}
        )
        stored_buy = MediaBuyFactory(tenant=tenant, principal=principal)
        buy = env.buy_for_product(product, config_class=MockProductConfig).model_copy(
            update={"media_buy_id": stored_buy.media_buy_id, "connection_id": connection.connection_id}
        )
        package_id = buy.packages[0].package_id
        MediaPackageFactory(media_buy=stored_buy, package_id=package_id)
        identity = PrincipalFactory.make_identity(tenant_id=tenant.tenant_id, principal_id=principal.principal_id)
        registry = delivery_simulator._active_simulations
        try:
            expected = pytest.raises(RuntimeError, match="seller rollback") if outcome == "rollback" else nullcontext()
            with expected, vendor_transaction(), MediaBuyUoW(tenant.tenant_id, dry_run=outcome == "preview") as unit:
                assert unit.connections is not None and unit.placements is not None
                snapshot = unit.connections.get_snapshot(buy.connection_id, decode_config=decode_connection_config)
                adapter = get_adapter(identity, snapshot)
                plan = adapter.plan(buy)
                assert not isinstance(plan, PlanRefusal)
                execute_bookings(
                    unit.placements,
                    {buy.connection_id: adapter},
                    {buy.connection_id: plan},
                    [],
                    identity=identity,
                    media_buy_id=buy.media_buy_id,
                    package_owners={package_id: buy.connection_id},
                )
                assert not registry.contains(buy.media_buy_id)
                if outcome == "rollback":
                    raise RuntimeError("seller rollback")
            assert registry.contains(buy.media_buy_id) == (outcome == "commit")
        finally:
            thread = registry.get(buy.media_buy_id)
            if thread is not None:
                delivery_simulator.stop_simulation(buy.media_buy_id)
                thread.join(timeout=5)
                assert not thread.is_alive()
