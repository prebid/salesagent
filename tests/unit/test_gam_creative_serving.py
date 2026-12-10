"""Assigned LICA serving intent at the existing SOAP boundary, without a new read.

Actual unchanged-resync wire regressions live in local-uc006-gam-assignment-trafficking.
These controls grade mixed vendor states and the precise statement sent to the same API.
"""

from datetime import UTC, datetime

import pytest
from googleads.ad_manager import StatementBuilder

from src.adapters.gam.managers.creatives import GAMCreativesManager
from src.core.exceptions import AdCPAdapterError
from tests.helpers.gam_client import SoapObject, gam_line_item, gam_tag_asset, stub_gam_client_manager

LICA = "LineItemCreativeAssociationService"
CREATE_LICA = (LICA, "createLineItemCreativeAssociations")


@pytest.fixture
def network():
    client_manager = stub_gam_client_manager(
        line_items=[gam_line_item(f"Line {line_id}", item_id=line_id) for line_id in ("23", "24", "25")]
    )
    # The real pinned SDK owns PQL value conversion, including list -> SetValue.
    client_manager.get_statement_builder.side_effect = StatementBuilder
    client = client_manager.get_client()
    manager = GAMCreativesManager(client_manager, "7")
    asset = gam_tag_asset("creative-a", line_item_id="23")
    return manager, client, asset


def _hold(client, states):
    held = [SoapObject(creativeId=91, lineItemId=int(line_id), status=status) for line_id, status in states.items()]
    client.created_objects[CREATE_LICA] = held
    return held


def _send(manager, asset):
    (result,) = manager.add_creative_assets("19", [asset], datetime.now(UTC))
    return result


@pytest.mark.parametrize(
    ("states", "assigned", "resumed"),
    [
        ({"23": "ACTIVE"}, ("23",), ()),
        ({"23": "INACTIVE"}, ("23",), ("23",)),
        ({"23": "ACTIVE", "24": "INACTIVE", "25": "INACTIVE"}, ("23", "24"), ("24",)),
    ],
    ids=["already-active", "held-assigned", "mixed-with-held-unassigned"],
)
def test_reused_creative_resumes_only_inactive_assigned_associations(network, states, assigned, resumed):
    manager, client, asset = network
    held = _hold(client, states)
    asset["platform_creative_id"] = "91"
    original = asset["package_assignments"][0]
    asset["package_assignments"] = [
        {**original, "package_id": f"package-{line_id}", "platform_line_item_id": line_id} for line_id in assigned
    ]
    result = _send(manager, asset)
    assert result.status == "approved"
    assert {str(row["lineItemId"]): row["status"] for row in held} == {
        line_id: "ACTIVE" if line_id in assigned else status for line_id, status in states.items()
    }
    lica = client.GetService(LICA)
    assert len(lica.getLineItemCreativeAssociationsByStatement.call_args_list) == 1
    actions = lica.performLineItemCreativeAssociationAction.call_args_list
    assert len(actions) == bool(resumed)
    if resumed:
        action, statement = actions[0].args
        assert action == {"xsi_type": "ActivateLineItemCreativeAssociations"}
        assert "lineItemId IN (:lineItemIds)" in statement["query"]
        values = {entry["key"]: entry["value"] for entry in statement["values"]}
        assert values["lineItemIds"] == {
            "xsi_type": "SetValue",
            "values": [{"value": int(line_id), "xsi_type": "NumberValue"} for line_id in resumed],
        }


@pytest.mark.parametrize("status", ["UNKNOWN", None, "UNRECOGNIZED"])
def test_unknown_held_association_status_is_not_reported_as_approved(network, status):
    manager, client, asset = network
    (held,) = _hold(client, {"23": status})
    if status is None:
        held.pop("status")
    asset["platform_creative_id"] = "91"
    result = _send(manager, asset)
    assert result.status == "failed"
    assert isinstance(result.error, AdCPAdapterError)
    assert result.error.error_code == "SERVICE_UNAVAILABLE"
    assert result.error.recovery == "transient"
    client.GetService(LICA).performLineItemCreativeAssociationAction.assert_not_called()


@pytest.mark.parametrize("status", ["ACTIVE", "INACTIVE", "UNKNOWN", None])
def test_new_association_uses_actual_create_response_status(network, status):
    manager, client, asset = network
    service = client.GetService(LICA)
    create = service.createLineItemCreativeAssociations.side_effect

    def respond(objects):
        rows = create(objects)
        for row in rows:
            if status is None:
                row.pop("status", None)
            else:
                row["status"] = status
        return rows

    service.createLineItemCreativeAssociations.side_effect = respond
    result = _send(manager, asset)
    if status in {"ACTIVE", "INACTIVE"}:
        assert result.status == "approved"
        assert client.created_objects[CREATE_LICA][0]["status"] == "ACTIVE"
        assert len(service.performLineItemCreativeAssociationAction.call_args_list) == (status == "INACTIVE")
    else:
        assert result.status == "failed"
        assert isinstance(result.error, AdCPAdapterError)
        service.performLineItemCreativeAssociationAction.assert_not_called()


def test_explicit_empty_scope_never_becomes_a_global_action(network):
    manager, client, _asset = network
    held = _hold(client, {"23": "INACTIVE", "25": "INACTIVE"})
    manager.set_creative_serving("91", serving=True, line_item_ids=())
    assert [row["status"] for row in held] == ["INACTIVE", "INACTIVE"]
    client.GetService(LICA).performLineItemCreativeAssociationAction.assert_not_called()


def test_default_hold_scope_still_holds_the_whole_creative(network):
    manager, client, _asset = network
    held = _hold(client, {"23": "ACTIVE", "25": "ACTIVE"})
    manager.set_creative_serving("91", serving=False)
    assert [row["status"] for row in held] == ["INACTIVE", "INACTIVE"]


@pytest.mark.parametrize("status", ["UNKNOWN", None])
def test_bad_second_held_status_refuses_before_any_lica_mutation(network, status):
    """The existing held read must be preflighted before the first LICA mutation.

    This is no whole-asset atomicity claim: earlier rotation/content work is outside
    this method. Both line items are already MANUAL so the meaningful prefix here
    is the association update/create/action boundary itself.
    """
    manager, client, asset = network
    for line_item in client.line_items:
        line_item["creativeRotationType"] = "MANUAL"
    held = _hold(client, {"23": "ACTIVE", "24": status})
    for row in held:
        row["manualCreativeRotationWeight"] = 100
    if status is None:
        held[1].pop("status")
    asset["platform_creative_id"] = "91"
    original = asset["package_assignments"][0]
    asset["package_assignments"] = [
        {**original, "package_id": f"package-{line_id}", "platform_line_item_id": line_id, "weight": 25}
        for line_id in ("23", "24")
    ]
    result = _send(manager, asset)
    assert result.status == "failed"
    assert isinstance(result.error, AdCPAdapterError)
    service = client.GetService(LICA)
    service.updateLineItemCreativeAssociations.assert_not_called()
    service.createLineItemCreativeAssociations.assert_not_called()
    service.performLineItemCreativeAssociationAction.assert_not_called()
    assert held[0]["manualCreativeRotationWeight"] == 100
