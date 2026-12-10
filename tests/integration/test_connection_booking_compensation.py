"""RFC2529 cross-connection undo through public booking and real native executors.

The contract under test is internal: reverse-order adapter cancellation and exact
operator survivor records. The buyer's original error is checked over REST; the
registered simulator's actual held state has no public vendor read endpoint.
No adapter, repository or seller implementation is substituted.
"""

import pytest

from src.adapters.mock_operations import _bookings
from src.core.database.models import AuditLog, MediaBuy, MediaBuyPlacement, WorkflowStep
from tests.factories import AdapterConfigFactory
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.request import CreateMediaBuyRequestFactory, GetMediaBuysRequestFactory, PackageRequestFactory
from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
from tests.harness.transport import Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _arrange(env, *, fail_cancel):
    tenant, _principal = env.setup_default_data(human_review_required=False)
    env.setup_default_account()
    owners = []
    products = []
    for index in range(1, 4):
        behavior = {"fail_on_create": True} if index == 3 else {}
        if fail_cancel and index == 2:
            behavior["fail_on_update_action"] = "archive_order"
        owner = AdapterConfigFactory(
            tenant=tenant,
            connection_id=f"connection-{index}",
            adapter_type="mock",
            config_json={"test_behavior": behavior},
        )
        owners.append(owner)
        products.append(
            env.setup_product_chain(tenant, product_id=f"product-{index}", connection_id=owner.connection_id)
        )
    env.get_session().commit()
    payload = CreateMediaBuyRequestFactory.payload(
        account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
        packages=[
            PackageRequestFactory.payload(
                product_id=product.product_id,
                pricing_option_id=option.pricing_option_id,
                budget=5000.0,
            )
            for product, option in products
        ],
    )
    return owners, payload


def _attempt(env, *, fail_cancel):
    owners, payload = _arrange(env, fail_cancel=fail_cancel)
    result = env.call_via(Transport.REST, **payload)
    result.assert_wire_error("SERVICE_UNAVAILABLE", recovery="transient")
    executed = sorted(env.query(AuditLog, operation="adapter.execute"), key=lambda row: row.log_id)
    assert [(row.adapter_id, row.success) for row in executed] == [
        ("connection-1", True),
        ("connection-2", True),
        ("connection-3", False),
    ]
    buy_id = executed[-1].details["media_buy_id"]
    cancellations = sorted(env.query(AuditLog, operation="adapter.execute_update"), key=lambda row: row.log_id)
    assert [(row.adapter_id, row.success) for row in cancellations] == [
        ("connection-2", not fail_cancel),
        ("connection-1", True),
    ]
    assert all(row.details["changes"] == [{"kind": "cancel", "package_id": None}] for row in cancellations)
    assert ("connection-3", buy_id) not in _bookings
    assert all(package["cancelled"] for package in _bookings[("connection-1", buy_id)]["packages"].values())
    return owners, payload, buy_id


def test_later_owner_failure_cancels_earlier_owners_newest_first_and_retry_is_safe(integration_db):
    with MediaBuyTransactionEnv() as env:
        owners, payload, buy_id = _attempt(env, fail_cancel=False)
        assert all(package["cancelled"] for package in _bookings[("connection-2", buy_id)]["packages"].values())
        env.get_session().expire_all()
        assert env.query(MediaBuy, media_buy_id=buy_id) == []
        assert env.query(MediaBuyPlacement, media_buy_id=buy_id) == []
        owners[-1].config_json = {"test_behavior": {}}
        env.get_session().commit()
        retried = env.call_via(Transport.REST, **payload)
        wire = retried.require_wire()
        assert wire["media_buy_id"] != buy_id
        assert len(wire["packages"]) == 3
        assert {row.connection_id for row in env.query(MediaBuyPlacement, media_buy_id=wire["media_buy_id"])} == {
            owner.connection_id for owner in owners
        }


def test_one_refused_cancel_does_not_prevent_other_cancels_or_invent_survivors(integration_db):
    with MediaBuyTransactionEnv() as env:
        _owners, _payload, buy_id = _attempt(env, fail_cancel=True)
        assert not any(
            package.get("cancelled", False) for package in _bookings[("connection-2", buy_id)]["packages"].values()
        )
        env.get_session().expire_all()
        [failed] = env.query(MediaBuy, media_buy_id=buy_id)
        assert failed.status == "failed" and failed.confirmed_at is None
        [survivor] = env.query(MediaBuyPlacement, media_buy_id=buy_id)
        assert survivor.connection_id == "connection-2"
        [step] = [
            row
            for row in env.query(WorkflowStep, tool_name="create_media_buy")
            if (row.transaction_details or {}).get("unreleased_placements")
        ]
        [recorded] = step.transaction_details["unreleased_placements"]
        assert recorded["connection_id"] == survivor.connection_id
        assert recorded["order_id"] == survivor.order_id
        read = env.call_via(
            Transport.REST,
            req=GetMediaBuysRequestFactory.build(
                account={"account_id": DEFAULT_TEST_ACCOUNT_ID}, media_buy_ids=[buy_id]
            ),
        )
        assert read.require_wire()["media_buys"] == []
