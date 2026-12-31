"""Observe the adapter calls that a get_media_buys response cannot distinguish (#2523)."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from src.adapters import mock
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
