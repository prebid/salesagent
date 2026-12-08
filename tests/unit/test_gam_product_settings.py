"""Vendor payload and prewrite controls for the shared product-settings reader.

CONFIGURATION_ERROR: pinned SDK-derived spec docs/snippets/compliance-error-codes.mdx
#error-code-configuration-error; seller-authored unsupported offsets are operator facts.
The internal projection is upstream ungraded. Actual v202602 WSDL has writable
appliedLabels, readonly effectiveAppliedLabels, and no skip-offset field.
"""

import copy
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from src.adapters.base import AdapterCreateRequest
from src.adapters.gam.managers.orders import GAMOrdersManager
from src.core.adapter_types import PlanRefusal
from src.core.exceptions import AdCPConfigurationError
from tests.factories import CreateMediaBuyRequestFactory, ProductFactory
from tests.helpers.gam_client import build_gam_adapter, stub_gam_client_manager
from tests.unit._gam_buy_helpers import _VECTORS, _adapter, _buy, _canonical_only_package, _placed_line_item


def test_legacy_line_item_writes_authored_labels_to_writable_field() -> None:
    payload = _placed_line_item(_canonical_only_package(), {"competitive_exclusion_labels": [42]})

    assert payload.get("appliedLabels") == [{"labelId": 42}]
    assert "effectiveAppliedLabels" not in payload


@pytest.mark.parametrize("offset", [0, 5000])
def test_configured_offset_refused_before_order_mutation(offset: int) -> None:
    client_manager = stub_gam_client_manager()
    client = client_manager.get_client()
    order_service = client.GetService("OrderService")
    order_service.createOrders.side_effect = AssertionError("order write before product validation")
    adapter = build_gam_adapter(client_manager)
    package = _canonical_only_package()
    product = ProductFactory.build(
        product_id=package.product_id,
        implementation_config={"targeted_ad_unit_ids": ["123"], "skip_offset": offset},
    )
    request = AdapterCreateRequest.from_buyer_request(CreateMediaBuyRequestFactory.build())
    with patch("src.core.database.database_session.get_db_session") as database:
        result = database.return_value.__enter__.return_value.scalars.return_value
        result.first.return_value = product
        result.all.return_value = []
        with pytest.raises(AdCPConfigurationError) as error:
            adapter.create_media_buy(
                request,
                [package],
                datetime(2030, 1, 1, tzinfo=UTC),
                datetime(2030, 1, 11, tzinfo=UTC),
            )

    assert error.value.field == "skip_offset"
    order_service.createOrders.assert_not_called()
    client.GetService("LineItemService").createLineItems.assert_not_called()


@pytest.mark.parametrize("offset", [0, 5000])
def test_direct_manager_refuses_later_offset_before_any_line_item_mutation(offset: int) -> None:
    client_manager = stub_gam_client_manager()
    service = client_manager.get_service("LineItemService")
    service.createLineItems.side_effect = AssertionError("line item write before whole-input validation")
    manager = GAMOrdersManager(client_manager, advertiser_id="123", trafficker_id="456")
    first = _canonical_only_package()
    later = first.model_copy(update={"package_id": "pkg_later"})
    with pytest.raises(AdCPConfigurationError) as error:
        manager.create_line_items(
            order_id="111",
            packages=[first, later],
            start_time=datetime(2030, 1, 1, tzinfo=UTC),
            end_time=datetime(2030, 1, 11, tzinfo=UTC),
            network_time_zone="America/New_York",
            products_map={
                first.package_id: {"implementation_config": {"targeted_ad_unit_ids": ["123"]}},
                later.package_id: {"implementation_config": {"targeted_ad_unit_ids": ["123"], "skip_offset": offset}},
            },
            package_pricing_info={
                package.package_id: {"pricing_model": "cpm", "rate": 5, "currency": "USD", "is_fixed": True}
                for package in (first, later)
            },
        )

    assert error.value.field == "skip_offset"
    service.createLineItems.assert_not_called()


def test_native_plan_refuses_the_same_authored_offset() -> None:
    vector = copy.deepcopy(_VECTORS[0])
    vector["buy"]["packages"][0]["product_config"]["skip_offset"] = 5000

    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))

    assert isinstance(result, PlanRefusal)
    assert [(problem.code, problem.field, problem.package_id) for problem in result.problems] == [
        ("CONFIGURATION_ERROR", "skip_offset", "pkg-001")
    ]
