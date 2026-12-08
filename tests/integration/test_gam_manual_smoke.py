"""The manual entrypoint must reach GAM with the current internal booking contract.

This is CLI/adapter compatibility, not a buyer-visible behavior: BDD cannot invoke
the manual entrypoint. Only Google's client is replaced; no live objects are made.
"""

import json
from unittest.mock import patch

import pytest
from sqlalchemy import event

from src.core.database.database_session import get_engine
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import gam_criteria_set, gam_criterion, stub_gam_client
from tests.manual._gam_smoke_helpers import GAMAutomationTester, SupportedTargetingTester

pytestmark = pytest.mark.integration


@pytest.fixture
def manual_gam_network(request, monkeypatch):
    from src.core.config import get_settings

    auth = get_settings().auth
    monkeypatch.setattr(auth, "gam_oauth_client_id", "gam-oauth-client.apps.googleusercontent.com")
    monkeypatch.setattr(auth, "gam_oauth_client_secret", "GOCSPX-gam-oauth-client-secret")
    client = stub_gam_client(**getattr(request, "param", {}))
    with patch(GAM_CLIENT_PATCH["gam_client"], return_value=client):
        yield client


@pytest.mark.requires_db
def test_manual_booking_reaches_gam_and_keeps_line_item_ids(integration_db, manual_gam_network):
    client = manual_gam_network
    tester = GAMAutomationTester("123456", "3000001", "2000001", "unused-test-token")
    tester.ad_unit_id = "4000001"
    statements = []

    def observe(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", observe)
    try:
        _ = tester.adapter  # Construct over real PostgreSQL, observing any compatibility reads.
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert statements == [], f"Manual adapter construction queried the seller database: {statements}"
    result = tester.test_automatic_activation()

    assert result["success"], result
    [order_call] = client.GetService("OrderService").createOrders.call_args_list
    assert str(order_call.args[0][0]["advertiserId"]) == "3000001"
    [line_call] = client.GetService("LineItemService").createLineItems.call_args_list
    assert line_call.args[0][0]["targeting"]["inventoryTargeting"]["targetedAdUnits"] == [
        {"adUnitId": "4000001", "includeDescendants": True}
    ]


def test_manual_lifecycle_uses_returned_ids_and_archives_every_booking(manual_gam_network):
    client = manual_gam_network
    tester = GAMAutomationTester("123456", "3000001", "2000001", "unused-test-token", ad_unit_id="4000001")
    results = tester.run_all_tests()

    assert len(results) == 4
    assert all(result["success"] for result in results), results
    assert tester.created_orders == []
    archives = [
        call
        for call in client.GetService("OrderService").performOrderAction.call_args_list
        if call.args[0]["xsi_type"] == "ArchiveOrders"
    ]
    assert len(archives) == 3
    booked_ids = [str(result["order_id"]) for result in results if "order_id" in result]
    assert len(set(booked_ids)) == 3
    assert sorted(str(call.args[1]["values"][0]["value"]["value"]) for call in archives) == sorted(booked_ids)


@pytest.fixture
def targeting_config_path(tmp_path):
    config = {
        "test_network": {"network_code": "123456"},
        "test_advertisers": {"primary_test_advertiser": "3000001"},
        "test_users": {"trafficker_id": "2000001"},
        "test_ad_units": {"root_ad_unit_id": "4000001"},
        "credentials": {"refresh_token": "unused-test-token"},
        "custom_targeting_keys": {"aee_segment": {"key_id": "11001", "example_values": ["sports", "news"]}},
    }
    config_path = tmp_path / "gam-smoke.json"
    config_path.write_text(json.dumps(config))
    return config_path


@pytest.mark.parametrize(
    "manual_gam_network",
    [{"custom_targeting_values": {(11001, "sports"): 448001, (11001, "news"): 448002}}],
    indirect=True,
)
def test_manual_custom_keys_and_combined_geo_reach_gam(targeting_config_path, manual_gam_network):
    tester = SupportedTargetingTester(targeting_config_path)
    client = manual_gam_network
    assert tester.run_all_tests()

    calls = client.GetService("LineItemService").createLineItems.call_args_list
    assert len(calls) == 2
    for call, value in zip(calls, (448001, 448002), strict=True):
        targeting = call.args[0][0]["targeting"]
        assert targeting["customTargeting"] == gam_criteria_set(
            "OR", [gam_criteria_set("AND", [gam_criterion(11001, [value])])]
        )
    # Google geo_targets.csv: California is21137 within United States2840.
    # The country AND region inclusion is the region, not their OR union.
    assert calls[1].args[0][0]["targeting"]["geoTargeting"]["targetedLocations"] == [{"id": "21137"}]
    assert tester.smoke.created_orders == []


def test_manual_custom_keys_refuse_duplicate_normalized_ids(targeting_config_path):
    config = json.loads(targeting_config_path.read_text())
    config["custom_targeting_keys"]["alias"] = {"key_id": "011001", "example_values": ["news"]}
    targeting_config_path.write_text(json.dumps(config))
    tester = SupportedTargetingTester(targeting_config_path)

    with pytest.raises(ValueError, match="Duplicate.*11001"):
        tester._custom_values()
