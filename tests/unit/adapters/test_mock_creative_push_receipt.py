"""The seller records the actual creative assignments a connection executes."""

import json
from unittest.mock import patch

import pytest

from src.adapters import mock_operations
from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_types import AssignmentToTraffic, CreativeTrafficSuccess
from src.core.audit_logger import _audit_jsonl_line
from src.core.tools._creative_delivery import traffic_assignments
from src.core.traffic_carrier import CreativeToTraffic, MediaRepresentation
from tests.factories import PrincipalFactory
from tests.helpers.placement_reporting import booked_placement

CLICK_URL = "https://advertiser.example.com/landing"


@pytest.fixture
def push(monkeypatch):
    identity = PrincipalFactory.make_identity()
    adapter = MockAdServer(
        config={},
        principal=identity.principal,
        tenant_id=identity.tenant_id,
        order_name_template=None,
        tenant_ai_config=None,
    )
    monkeypatch.setattr(mock_operations, "_bookings", {})
    placement = booked_placement("buy", ["pkg_1", "pkg_2"], "connection")
    adapter.connection_id = placement.connection_id
    assignments = tuple(
        AssignmentToTraffic(
            package_id=package_id,
            creative=CreativeToTraffic(
                creative_id=creative_id,
                format_kind="image",
                option_sizes=(),
                option_size_ranges=(),
                representation=MediaRepresentation(asset_type="image", url=f"https://example.com/{creative_id}.png"),
                clickthrough_url=CLICK_URL,
            ),
            weight=weight,
        )
        for package_id, creative_id, weight in [("pkg_1", "a", 70), ("pkg_1", "b", 30), ("pkg_2", "a", 100)]
    )
    with patch("src.core.tools._adapter_audit.get_audit_logger") as audit:
        results = traffic_assignments(identity, [placement], {"connection": adapter}, {"connection": assignments})
    assert all(isinstance(item.outcome, CreativeTrafficSuccess) for item in results["connection"])
    [call] = audit.return_value.log_operation.call_args_list
    details = call.kwargs["details"]
    return identity, placement, assignments, call.kwargs, json.loads(_audit_jsonl_line(details))


class TestCreativePushReceipt:
    def test_the_record_is_one_call_naming_this_adapters_operation(self, push):
        identity, placement, assignments, call, _ = push
        assert call == {
            "operation": "execute_creatives",
            "principal_id": identity.principal.principal_id,
            "principal_name": identity.principal.name,
            "adapter_id": placement.connection_id,
            "success": True,
            "error": None,
            "details": {
                "connection_id": placement.connection_id,
                "media_buy_id": placement.media_buy_id,
                "line_items": placement.line_items,
                "creative_count": 2,
                "assignments": assignments,
            },
        }

    def test_the_receipt_carries_the_assets_as_handed(self, push):
        _, placement, assignments, _, details = push
        assert details["assignments"] == [assignment.model_dump(mode="json") for assignment in assignments]
        assert details["line_items"] == {key: list(ids) for key, ids in placement.line_items.items()}

    def test_the_click_destination_is_in_the_receipt(self, push):
        *_, details = push
        assert [row["creative"]["clickthrough_url"] for row in details["assignments"]] == [CLICK_URL] * 3

    def test_the_count_the_admin_activity_view_reads_is_retained(self, push):
        *_, details = push
        assert details["creative_count"] == 2

    def test_the_receipt_survives_json_serialization_unchanged(self, push):
        *_, details = push
        assert json.loads(json.dumps(details)) == details
