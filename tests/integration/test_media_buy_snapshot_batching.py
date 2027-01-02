"""Observe the adapter calls that a get_media_buys response cannot distinguish (#2523)."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from src.adapters import mock
from src.core.adapter_factory import ConnectionKey
from src.core.schemas._base import GetMediaBuysRequest
from tests.harness.media_buy_create_list import MediaBuyCreateListEnv


@pytest.mark.requires_db
@pytest.mark.parametrize("include_snapshot", [False, True])
def test_get_media_buys_batches_stored_line_items_only_when_requested(
    integration_db: Any, mocker: MockerFixture, include_snapshot: bool
) -> None:
    with MediaBuyCreateListEnv() as env:
        _, _, product, _ = env.setup_media_buy_data()
        env.sell_through_tenant_adapter()
        first = env.book_at_ad_server(
            order_id="100", line_items={"banner": "101", "video": "102"}, product=product, status="active"
        )
        second = env.book_at_ad_server(order_id="200", line_items={"banner": "201"}, product=product, status="active")
        buy_ids = [first.media_buy_id, second.media_buy_id]
        snapshots = mocker.spy(mock.Adapter, "get_packages_snapshot")
        response = env.call_impl(req=GetMediaBuysRequest(media_buy_ids=buy_ids, include_snapshot=include_snapshot))

        assert sorted(buy.media_buy_id for buy in response.media_buys) == sorted(buy_ids)
        expected = [
            (first.media_buy_id, "banner", "101"),
            (first.media_buy_id, "video", "102"),
            (second.media_buy_id, "banner", "201"),
        ]
        # Row order can vary. Keep duplicate references and separate calls visible.
        batches = [sorted(call.args[1]) for call in snapshots.call_args_list]
        assert batches == ([sorted(expected)] if include_snapshot else [])


@pytest.mark.requires_db
def test_get_media_buys_hands_each_adapter_only_its_own_groups_references(
    integration_db: Any, mocker: MockerFixture
) -> None:
    """Two groups at the adapter boundary: each adapter reads the snapshots of its own buys only.

    Every product of a seller sits on its one connection until #2890 keys products by their own,
    so the grouping key here is the product, the shape #2890 gives ``_key``. Two buys book the
    first product and one the second, so the factory builds one adapter per group.
    """
    with MediaBuyCreateListEnv() as env:
        tenant, _, product, _ = env.setup_media_buy_data()
        other_product, _ = env.setup_product_chain(tenant, product_id="prod_2")
        env.sell_through_tenant_adapter()
        first = env.book_at_ad_server(
            order_id="100", line_items={"banner": "101", "video": "102"}, product=product, status="active"
        )
        second = env.book_at_ad_server(
            order_id="200", line_items={"banner": "201"}, product=other_product, status="active"
        )
        third = env.book_at_ad_server(order_id="300", line_items={"audio": "301"}, product=product, status="active")
        mocker.patch("src.core.adapter_factory._key", side_effect=lambda p: ConnectionKey(p.product_id))
        snapshots = mocker.spy(mock.Adapter, "get_packages_snapshot")
        buy_ids = [first.media_buy_id, second.media_buy_id, third.media_buy_id]
        env.call_impl(req=GetMediaBuysRequest(media_buy_ids=buy_ids, include_snapshot=True))

        by_adapter = {id(call.args[0]): sorted(call.args[1]) for call in snapshots.call_args_list}
        assert len(snapshots.call_args_list) == len(by_adapter) == 2, snapshots.call_args_list
        assert sorted(by_adapter.values()) == sorted(
            [
                sorted(
                    [
                        (first.media_buy_id, "banner", "101"),
                        (first.media_buy_id, "video", "102"),
                        (third.media_buy_id, "audio", "301"),
                    ]
                ),
                [(second.media_buy_id, "banner", "201")],
            ]
        )
