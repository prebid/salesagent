"""Adapter reads preserve a caller's real PostgreSQL transaction.

BDD cannot place an uncommitted write and a retained row lock around an
adapter call inside the seller's unit. These repository/adapter contracts
exercise the actual Mock/GAM methods; only Google's client/download are
replaced by the existing harness. Wire delivery remains covered by UC-004.
"""

from datetime import UTC, datetime, timedelta

import pytest
from flask import before_render_template
from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.mock_ad_server import MockAdServer
from src.core import config
from src.core.database.models import AdapterConfig, MediaBuy, MediaPackage
from src.core.database.repositories.media_buy import stored_line_item_id
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.helpers.adapter_helpers import get_adapter
from src.core.schemas import AdapterGetMediaBuyDeliveryResponse, DeliveryStatus, ReportingPeriod
from tests.factories import (
    DeliverySimulationConfigFactory,
    GAMLineItemFactory,
    MediaBuyFactory,
    MediaPackageFactory,
    PrincipalFactory,
    TenantFactory,
)
from tests.harness.admin_client import AdminClient
from tests.harness.delivery_poll import DeliveryPollEnv
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import GAM_REPORT_DOWNLOAD_URL

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NOW = datetime(2026, 1, 7, tzinfo=UTC)
PERIOD = ReportingPeriod(start=NOW - timedelta(days=7), end=NOW)
LINE_ITEM_ID = "6000001"


class ReadEnv(DeliveryPollEnv):
    """Real adapter/controller paths with external SOAP and HTTP boundaries."""

    EXTERNAL_PATCHES = {"gam_client": GAM_CLIENT_PATCH["gam_client"]}

    def _configure_mocks(self):
        self._configure_gam_client()


@pytest.fixture
def read_env(integration_db):
    with ReadEnv() as env:
        tenant, principal = env.setup_default_data()
        buy = MediaBuyFactory(tenant=tenant, principal=principal, status="active", currency="EUR")
        package = MediaPackageFactory(
            media_buy=buy,
            package_config={"platform_line_item_id": int(LINE_ITEM_ID), "product_id": "prod_delivery"},
        )
        env.get_session().commit()
        yield env, tenant, principal, buy.media_buy_id, package.package_id


def _read_adapter(env, tenant, principal, kind):
    if kind.startswith("gam"):
        env.report_through_gam(advertiser_id="3000001", impressions=2500, spend=12.5)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=principal.principal_id,
        platform_mappings=principal.platform_mappings,
        ad_server="google_ad_manager" if kind.startswith("gam") else "mock",
    )
    adapter = get_adapter(identity)
    assert isinstance(adapter, GoogleAdManager if kind.startswith("gam") else MockAdServer)
    return adapter


def _set_seed_enabled(monkeypatch, enabled):
    # The existing setting is loaded at its real configuration boundary.
    monkeypatch.setattr(config, "_settings", config.get_settings())
    monkeypatch.setenv("ADCP_TESTING", "true" if enabled else "false")
    config.load_settings()
    assert config.get_settings().mock_delivery_seed_enabled is enabled


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
@pytest.mark.parametrize("kind", ["gam-delivery", "gam-snapshot", "mock-seeded", "mock-absent", "mock-disabled"])
def test_adapter_reads_preserve_caller_transaction(read_env, monkeypatch, kind, rollback):
    env, tenant, principal, media_buy_id, package_id = read_env
    # Exercise the existing named deployment setting through its actual loader,
    # without inventing an adapter test flag or replacing its production read.
    _set_seed_enabled(monkeypatch, kind != "mock-disabled")
    seeded = None
    if kind in ("mock-seeded", "mock-disabled"):
        row = DeliverySimulationConfigFactory(tenant=tenant, media_buy_id=media_buy_id)
        seeded = AdapterGetMediaBuyDeliveryResponse.model_validate(row.response_payload)
    if kind == "gam-snapshot":
        GAMLineItemFactory(
            tenant=tenant,
            line_item_id=LINE_ITEM_ID,
            cost_type="CPM",
            cost_per_unit=5.0,
            stats_impressions=2500,
            stats_clicks=10,
        )
        foreign = TenantFactory()
        GAMLineItemFactory(tenant=foreign, line_item_id=LINE_ITEM_ID, stats_impressions=999999)
    adapter = _read_adapter(env, tenant, principal, kind)
    original_name = env.get_one(MediaBuy, media_buy_id=media_buy_id).name
    sentinel = "uncommitted adapter-read sentinel"

    with MediaBuyUoW(tenant.tenant_id, dry_run=rollback) as unit:
        repo = unit.media_buys
        assert repo is not None
        repo.lock_revision(media_buy_id)
        buy = repo.update_fields(media_buy_id, name=sentinel)
        packages = repo.get_packages(media_buy_id)
        assert buy is not None and packages
        session = object_session(buy)
        assert session is not None
        transaction = session.get_transaction()
        assert transaction is not None
        if kind == "gam-snapshot":
            line_item_id = stored_line_item_id(packages[0])
            assert line_item_id == LINE_ITEM_ID
            result = adapter.get_packages_snapshot(
                [(media_buy_id, package_id, line_item_id)], cached_stats=repo.snapshot_stats([line_item_id])
            )
        else:
            inputs = repo.delivery_inputs(
                buy, packages, include_simulation=config.get_settings().mock_delivery_seed_enabled
            )
            assert inputs.package_line_item_ids == ((package_id, LINE_ITEM_ID),)
            result = adapter.get_media_buy_delivery(media_buy_id, PERIOD, NOW, delivery_inputs=inputs)

        assert session.get_transaction() is transaction, "adapter read ended the caller's transaction"
        assert object_session(buy) is session
        assert all(object_session(package) is session for package in packages)
        env.get_session().expire_all()
        assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == original_name
        if kind == "gam-snapshot":
            snapshot = result[media_buy_id][package_id]
            assert snapshot is not None
            assert (snapshot.impressions, snapshot.spend, snapshot.clicks) == (2500, 12.5, 10)
        elif kind == "gam-delivery":
            assert env.gam_report_downloads == [GAM_REPORT_DOWNLOAD_URL]
            assert result.currency == "EUR"
            assert result.by_package[0].package_id == package_id
            assert (result.by_package[0].impressions, result.by_package[0].spend) == (2500, 12.5)
        elif kind == "mock-seeded":
            assert result == seeded
        else:
            assert result.by_package == []
            assert result.totals.impressions >= 8000

    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == (original_name if rollback else sentinel)


def test_cached_snapshot_values_and_missing_rows_are_tenant_scoped(read_env):
    env, tenant, principal, media_buy_id, package_id = read_env
    now = datetime.now(UTC)
    old = now - timedelta(hours=1)
    cases = [
        ("6100001", "DELIVERING", "CPM", 5.0, 2500, 10, old, 12.5, DeliveryStatus.delivering),
        ("6100002", "READY", "VCPM", 5.0, 0, 0, old, 0, DeliveryStatus.not_delivering),
        ("6100003", "COMPLETED", "CPC", 7.0, 1000, 20, old, 0, DeliveryStatus.completed),
        ("6100004", "EXHAUSTED", "VCPM", 2.0, 4000, 0, now + timedelta(hours=1), 8, DeliveryStatus.budget_exhausted),
    ]
    for line_id, status, cost_type, cost, impressions, clicks, synced, _spend, _delivery in cases:
        GAMLineItemFactory(
            tenant=tenant,
            line_item_id=line_id,
            status=status,
            cost_type=cost_type,
            cost_per_unit=cost,
            stats_impressions=impressions,
            stats_clicks=clicks,
            last_synced=synced,
        )
    foreign = TenantFactory()
    GAMLineItemFactory(tenant=foreign, line_item_id="6100005", stats_impressions=999999)
    adapter = _read_adapter(env, tenant, principal, "gam-snapshot")
    line_ids = [case[0] for case in cases] + ["6100005", "6100006"]
    refs = [(media_buy_id, f"{package_id}-{line_id}", line_id) for line_id in line_ids]
    refs.append((media_buy_id, "unbooked", None))
    with MediaBuyUoW(tenant.tenant_id) as unit:
        assert unit.media_buys is not None
        stats = unit.media_buys.snapshot_stats(line_ids)
        assert {row.line_item_id for row in stats} == {case[0] for case in cases}
    # The adapter operates on values after the read unit has closed, as list does.
    before_snapshot = datetime.now(UTC)
    snapshots = adapter.get_packages_snapshot(refs, cached_stats=stats)[media_buy_id]
    after_snapshot = datetime.now(UTC)
    for line_id, _status, _cost_type, _cost, impressions, clicks, synced, spend, delivery in cases:
        snapshot = snapshots[f"{package_id}-{line_id}"]
        assert snapshot is not None
        assert (snapshot.impressions, snapshot.spend, snapshot.clicks) == (impressions, spend, clicks or None)
        assert snapshot.as_of == synced
        assert snapshot.delivery_status == delivery
        assert (
            max(0, int((before_snapshot - synced).total_seconds()))
            <= snapshot.staleness_seconds
            <= max(0, int((after_snapshot - synced).total_seconds()))
        )
    assert snapshots[f"{package_id}-6100005"] is None
    assert snapshots[f"{package_id}-6100006"] is None
    assert snapshots["unbooked"] is None


def test_delivery_inputs_preserve_each_stored_package_association(read_env):
    """The repository keeps both actual associations to the same vendor line item.

    This is the legacy persistence projection, not a buyer-visible report or a
    claim about B4's future multi-lineitem-per-package producer.
    """
    env, tenant, _principal, media_buy_id, package_id = read_env
    MediaPackageFactory(
        media_buy=env.get_one(MediaBuy, media_buy_id=media_buy_id),
        package_id="second-package-sharing-vendor-item",
        package_config={"platform_line_item_id": LINE_ITEM_ID},
    )
    foreign = TenantFactory()
    foreign_buy = MediaBuyFactory(tenant=foreign, currency="GBP")
    MediaPackageFactory(
        media_buy=foreign_buy,
        package_id="foreign-package",
        package_config={"platform_line_item_id": LINE_ITEM_ID},
    )
    with MediaBuyUoW(tenant.tenant_id) as unit:
        repo = unit.media_buys
        assert repo is not None
        buy = repo.get_by_id(media_buy_id)
        assert buy is not None
        inputs = repo.delivery_inputs(buy, repo.get_packages(media_buy_id), include_simulation=False)
    assert inputs.currency == "EUR"
    assert set(inputs.package_line_item_ids) == {
        (package_id, LINE_ITEM_ID),
        ("second-package-sharing-vendor-item", LINE_ITEM_ID),
    }
    assert len(inputs.package_line_item_ids) == 2


def test_admin_delivery_setup_preserves_its_current_read_transaction(read_env, monkeypatch):
    env, tenant, _principal, media_buy_id, _package_id = read_env
    _set_seed_enabled(monkeypatch, True)
    DeliverySimulationConfigFactory(tenant=tenant, media_buy_id=media_buy_id)
    scopes = []
    rendered = []

    def observe_config_read(state):
        # Owner resolution intentionally precedes the route's working read scope.
        # Capture only the later configuration read, after packages are attached.
        mapper = state.bind_mapper
        if (
            mapper is not None
            and mapper.class_ is AdapterConfig
            and any(
                isinstance(row, MediaPackage) and row.media_buy_id == media_buy_id
                for row in state.session.identity_map.values()
            )
        ):
            scopes.append((state.session, state.session.get_transaction()))

    def observe_render(_sender, template, context, **_extra):
        if template.name != "media_buy_detail.html":
            return
        assert len(scopes) == 1, "the admin page did not reach its caller-owned configuration read"
        session, transaction = scopes[0]
        assert transaction is not None and session.get_transaction() is transaction
        assert all(object_session(item["package"]) is session for item in context["packages"])
        assert context["delivery_metrics"]["impressions"] == 0
        rendered.append(template.name)

    event.listen(Session, "do_orm_execute", observe_config_read)
    before_render_template.connect(observe_render, weak=False)
    client = AdminClient()
    try:
        client.authenticate(tenant.tenant_id)
        response = client.request("get", f"/tenant/{tenant.tenant_id}/media-buy/{media_buy_id}")
        assert response.status_code == 200
        assert rendered == ["media_buy_detail.html"]
    finally:
        client.close()
        before_render_template.disconnect(observe_render)
        event.remove(Session, "do_orm_execute", observe_config_read)
