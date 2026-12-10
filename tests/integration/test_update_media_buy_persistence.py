"""The update route resolves a committed buy by its database ID."""

import pytest

from src.core.schemas import UpdateMediaBuyRequest
from tests.factories import MediaBuyFactory
from tests.factories.request import fresh_idempotency_key
from tests.harness.media_buy_dual import MediaBuyDualEnv
from tests.harness.transport import Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def seller(integration_db):
    with MediaBuyDualEnv() as env:
        tenant, principal, _, _ = env.setup_media_buy_data()
        yield env, tenant, principal


def _lookup_update(env, media_buy_id):
    return env.call_via(
        Transport.REST,
        req=UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key=fresh_idempotency_key(),
            media_buy_id=media_buy_id,
        ),
    )


def test_update_media_buy_with_database_persisted_buy(seller):
    env, tenant, principal = seller
    buy = MediaBuyFactory(tenant=tenant, principal=principal, status="active")
    wire = _lookup_update(env, buy.media_buy_id).require_wire()
    assert wire["status"] == "completed"
    assert wire["media_buy_id"] == buy.media_buy_id


def test_update_media_buy_requires_media_buy_id(seller):
    env, _, _ = seller
    _lookup_update(env, "nonexistent_ref").assert_wire_error(
        "MEDIA_BUY_NOT_FOUND", details={"media_buy_id": "nonexistent_ref"}
    )
