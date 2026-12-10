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

from src.core.adapter_types import Placement
from src.core.database.models import AdapterConfig, MediaBuy, MediaPackage
from src.core.database.repositories.placement import PlacementRepository
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.helpers.adapter_helpers import get_adapter
from src.core.helpers.placement_helpers import placed_connections
from src.core.schemas import ReportingPeriod
from tests.factories import (
    DeliverySimulationConfigFactory,
    MediaBuyFactory,
    MediaPackageFactory,
    PrincipalFactory,
    TenantFactory,
)
from tests.harness.admin_client import AdminClient
from tests.harness.delivery_poll import DeliveryPollEnv
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import GAM_REPORT_DOWNLOAD_URL, SoapObject, gam_delivery_row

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
        yield env, tenant, principal


def _book_readable_buy(tenant, principal):
    buy = MediaBuyFactory(tenant=tenant, principal=principal, status="active", currency="EUR")
    return buy.media_buy_id, buy.packages[0].package_id


def _place(env, tenant, buy_id, package_items, *, order_id="123", advertiser_id="3000001"):
    placed = Placement(
        connection_id=tenant.adapter_config.connection_id,
        media_buy_id=buy_id,
        order_id=order_id,
        advertiser_id=advertiser_id,
        line_items=package_items,
    )
    PlacementRepository(env.get_session(), tenant.tenant_id).save(placed)
    env.get_session().commit()
    return placed


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
@pytest.mark.parametrize("kind", ["gam-delivery", "gam-snapshot", "mock-seeded", "mock-absent"])
def test_adapter_reads_preserve_caller_transaction(read_env, kind, rollback):
    env, tenant, principal = read_env
    order_id = "123"
    if kind.startswith("gam"):
        env.sell_through_gam(advertiser_id="3000001", products=())
        env._configure_gam_client(primary_currency="EUR")
        client = env.mock["gam_client"].return_value
        order = client.GetService("OrderService").createOrders([{"name": "Booked order", "advertiserId": 3000001}])[0]
        order_id = str(order["id"])
        client.line_items.append(
            SoapObject(
                id=int(LINE_ITEM_ID),
                orderId=order["id"],
                status="DELIVERING",
                costType="CPM",
                stats={"impressionsDelivered": 2500, "clicksDelivered": 10},
                costPerUnit={"microAmount": 5000000, "currencyCode": "EUR"},
            )
        )
        env.serve_gam_report_rows(
            [
                gam_delivery_row(
                    advertiser_id="3000001",
                    order_id=order_id,
                    line_item_id=LINE_ITEM_ID,
                    impressions=2500,
                    spend=12.5,
                )
            ]
        )
    media_buy_id, package_id = _book_readable_buy(tenant, principal)
    if kind == "mock-seeded":
        seeded = env._build_adapter_delivery(media_buy_id, 2500, 12.5, package_id, 10, None)
        DeliverySimulationConfigFactory(
            tenant=tenant, media_buy_id=media_buy_id, response_payload=seeded.model_dump(mode="json")
        )
    _place(env, tenant, media_buy_id, {package_id: (LINE_ITEM_ID,)}, order_id=order_id)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id,
        principal_id=principal.principal_id,
        platform_mappings=principal.platform_mappings,
        ad_server=tenant.ad_server,
    )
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
        [(connection, [placement])] = placed_connections(unit, [media_buy_id])
        adapter = get_adapter(identity, connection, simulation_reports=repo.simulation_reports([media_buy_id]))
        if kind == "gam-snapshot":
            snapshot = adapter.snapshot([placement]).rows[LINE_ITEM_ID]
            assert snapshot is not None
            assert (snapshot.impressions, snapshot.spend, snapshot.clicks) == (2500, 12.5, 10)
        else:
            report = adapter.report(placement, PERIOD)
            metrics = report.rows[LINE_ITEM_ID].metrics
            expected = (0, 0) if kind == "mock-absent" else (2500, 12.5)
            assert (metrics.impressions, metrics.spend) == expected
            if kind == "gam-delivery":
                assert env.gam_report_downloads == [GAM_REPORT_DOWNLOAD_URL]
                assert report.currency == "EUR"
        assert session.get_transaction() is transaction
        assert object_session(buy) is session
        assert all(object_session(package) is session for package in packages)
        env.get_session().expire_all()
        assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == original_name
    env.get_session().expire_all()
    assert env.get_one(MediaBuy, media_buy_id=media_buy_id).name == (original_name if rollback else sentinel)


def test_placed_connections_and_reads_are_tenant_scoped(read_env):
    env, tenant, principal = read_env
    media_buy_id, package_id = _book_readable_buy(tenant, principal)
    buy = env.get_one(MediaBuy, media_buy_id=media_buy_id)
    second = MediaPackageFactory(media_buy=buy)
    _place(env, tenant, media_buy_id, {package_id: (LINE_ITEM_ID,), second.package_id: (LINE_ITEM_ID,)})
    foreign = TenantFactory()
    foreign_buy = MediaBuyFactory(tenant=foreign)
    DeliverySimulationConfigFactory(tenant=foreign, media_buy_id=foreign_buy.media_buy_id)
    with MediaBuyUoW(tenant.tenant_id) as unit:
        assert unit.media_buys is not None
        [(connection, [placed])] = placed_connections(unit, [media_buy_id, foreign_buy.media_buy_id])
        assert unit.media_buys.simulation_reports([foreign_buy.media_buy_id]) == {}
    assert connection.tenant_id == tenant.tenant_id
    assert placed.line_items == {package_id: (LINE_ITEM_ID,), second.package_id: (LINE_ITEM_ID,)}


def test_admin_delivery_setup_preserves_its_current_read_transaction(read_env):
    env, tenant, principal = read_env
    media_buy_id, package_id = _book_readable_buy(tenant, principal)
    _place(env, tenant, media_buy_id, {package_id: (LINE_ITEM_ID,)})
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
