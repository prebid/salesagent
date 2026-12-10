"""The live GAM oracle identifies stored native receipts, independently of creative content.

This is the harness's database-to-vendor-ID contract, rather than a buyer operation:
BDD exercises the vendor readback after public booking and trafficking. Factories and
real PostgreSQL supply the same persisted receipt documents the live server writes.
"""

import pytest

from tests.factories import CreativeFactory
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_readback_uses_all_native_size_receipts_on_the_scenarios_connection(integration_db):
    with MediaBuyTransactionEnv() as env:
        tenant, buyer = env.setup_default_data()
        env.sell_through_gam(advertiser_id="3000001", products=[])
        CreativeFactory(
            tenant=tenant,
            principal=buyer,
            data={
                "ad_server_creative_id": "9000000",
                "platform_creatives_by_connection": {
                    tenant.adapter_config.connection_id: [
                        {"platform_creative_id": "9000001", "size": {"width": 300, "height": 250}},
                        {"platform_creative_id": "9000002", "size": {"width": 728, "height": 90}},
                    ],
                    "another-connection": [{"platform_creative_id": "9000003"}],
                },
            },
        )
        CreativeFactory(tenant=tenant, principal=buyer, data={"ad_server_creative_id": "9000004"})
        CreativeFactory(data={"ad_server_creative_id": "9000005"})

        assert set(env._recorded_creative_ids()) == {"9000001", "9000002", "9000004"}
