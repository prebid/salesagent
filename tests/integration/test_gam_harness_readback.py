"""The live GAM oracle identifies stored native receipts, independently of creative content.

This is the harness's database-to-vendor-ID contract, rather than a buyer operation:
BDD exercises the vendor readback after public booking and trafficking. Factories and
real PostgreSQL supply the same persisted receipt documents the live server writes.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import event

from src.core.config import GamSuiteNetwork
from tests.factories import AdapterConfigFactory, CreativeFactory
from tests.harness.gam import _read_back_from_the_configured_network
from tests.harness.gam_network import ConfiguredGamNetwork
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("subject", ["creative_receipts", "orders"])
@pytest.mark.parametrize("other_connection", [False, True])
def test_readback_uses_existing_receipts_without_committing_or_seeding(integration_db, subject, other_connection):
    with MediaBuyTransactionEnv() as env:
        tenant, buyer = env.setup_default_data()
        env.sell_through_gam(advertiser_id="3000001", products=[])
        connection_id = tenant.adapter_config.connection_id
        if other_connection:
            AdapterConfigFactory(tenant=tenant, adapter_type="mock", connection_id="another-connection")
        CreativeFactory(
            tenant=tenant,
            principal=buyer,
            data={
                "ad_server_creative_id": "9000000",
                "platform_creatives_by_connection": {
                    connection_id: [
                        {"platform_creative_id": "9000001", "size": {"width": 300, "height": 250}},
                        {"platform_creative_id": "9000002", "size": {"width": 728, "height": 90}},
                    ],
                    "another-connection": [{"platform_creative_id": "9000003"}],
                },
            },
        )
        CreativeFactory(tenant=tenant, principal=buyer, data={"ad_server_creative_id": "9000004"})
        CreativeFactory(data={"ad_server_creative_id": "9000005"})

        env._gam_network = ConfiguredGamNetwork(
            GamSuiteNetwork(service_account_json="{}", network_code="123456", advertiser_id="3000001", ad_unit_ids=()),
            manager=SimpleNamespace(get_service=env.mock["gam_client"].return_value.GetService),
        )
        commits = []
        statements = []

        def committed(session):
            commits.append(session)

        def executed(connection, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        session = env.get_session()
        engine = session.get_bind()
        event.listen(session, "after_commit", committed)
        event.listen(engine, "before_cursor_execute", executed)
        try:
            if subject == "creative_receipts":
                expected = {"9000001", "9000002"}
                if not other_connection:
                    expected.add("9000004")
                assert set(env._recorded_creative_ids()) == expected
            else:
                assert _read_back_from_the_configured_network(env, "OrderService", "createOrders") == []
        finally:
            event.remove(session, "after_commit", committed)
            event.remove(engine, "before_cursor_execute", executed)

        assert not commits, "observing GAM committed the seller's session"
        assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements), statements
        if subject == "orders":
            assert not statements, "reading GAM orders queried seller creative/configuration rows"
