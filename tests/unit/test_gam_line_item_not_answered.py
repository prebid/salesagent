"""A package GAM answers with no line item stops the creation of the order's line items.

``create_line_items`` returns the line item ids by position, and the adapter pairs them with
the packages by position. A package skipped without an error would shift every later id onto
the wrong package, so the first one GAM does not answer fails the create and nothing more is
sent. Unobserved on a real network; the guard is against a silent skip.

WHY A UNIT TEST: the subject is the calls ``GAMOrdersManager.create_line_items`` makes to the
ad server, which a buyer never sees. The only stub is the GAM SOAP client.
"""

from datetime import UTC, datetime
from typing import Any

import pytest

from src.adapters.gam.managers.orders import GAMOrdersManager
from src.core.exceptions import AdCPLineItemError
from src.core.schemas import MediaPackage


class _LineItemServiceAnsweringNothing:
    """The GAM ``LineItemService``, answering every create with no line item."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def createLineItems(self, line_items: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: N802
        self.sent.extend(line_items)
        return []


class _ClientManager:
    def __init__(self, line_item_service: _LineItemServiceAnsweringNothing) -> None:
        self._line_item_service = line_item_service

    def get_service(self, name: str) -> _LineItemServiceAnsweringNothing:
        assert name == "LineItemService", f"unexpected GAM service requested: {name}"
        return self._line_item_service


def _package(package_id: str) -> MediaPackage:
    return MediaPackage(
        package_id=package_id,
        name=f"Package {package_id}",
        delivery_type="non_guaranteed",
        cpm=5.0,
        impressions=1000,
        format_ids=[],
        product_id="prod_1",
    )


def test_the_first_package_gam_does_not_answer_fails_the_create_and_nothing_more_is_sent() -> None:
    service = _LineItemServiceAnsweringNothing()
    manager = GAMOrdersManager(_ClientManager(service), advertiser_id="adv_1", trafficker_id="traf_1")
    implementation_config = {
        "targeted_ad_unit_ids": ["23312403859"],
        "creative_placeholders": [{"width": 300, "height": 250, "expected_creative_count": 1}],
    }
    pricing = {"pricing_model": "cpm", "rate": 5.0, "currency": "USD", "is_fixed": True}

    with pytest.raises(AdCPLineItemError):
        manager.create_line_items(
            order_id="99887766",
            packages=[_package("pkg_1"), _package("pkg_2")],
            start_time=datetime(2026, 1, 1, tzinfo=UTC),
            end_time=datetime(2026, 1, 31, tzinfo=UTC),
            network_time_zone="America/New_York",
            products_map={
                "pkg_1": {"implementation_config": implementation_config},
                "pkg_2": {"implementation_config": implementation_config},
            },
            package_pricing_info={"pkg_1": pricing, "pkg_2": pricing},
        )

    assert len(service.sent) == 1, f"GAM was sent {len(service.sent)} line items after the first went unanswered"
