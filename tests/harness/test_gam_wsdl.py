"""The external-client stand-in refuses requests the selected SOAP schema cannot carry."""

import hashlib
import json
import shutil
from copy import deepcopy
from unittest.mock import Mock

import pytest
import requests
from googleads import ad_manager

from tests.helpers import gam_wsdl
from tests.helpers.gam_client import GAM_CREATE_METHODS, stub_gam_client


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("WSDL validation attempted network I/O")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)


@pytest.mark.parametrize(
    "service,operation,args",
    [
        ("OrderService", "createOrders", ([{"unknown": True}],)),
        ("CreativeService", "createCreatives", ([{"xsi_type": "NotACreative"}],)),
        ("CreativeService", "createCreatives", ([{"xsi_type": "Size", "width": 300, "height": 250}],)),
        ("CreativeService", "createCreatives", ([{"xsi_type": "ImageRedirectCreative", "size": {"width": "wide"}}],)),
        (
            "CreativeService",
            "createCreatives",
            ([{"xsi_type": "ImageRedirectCreative", "destinationUrlType": "BOGUS"}],),
        ),
        # Creative is abstract in the schema: without a concrete type no object can be serialized.
        ("CreativeService", "createCreatives", ([{"name": "missing concrete type"}],)),
        ("LineItemService", "updateLineItems", ([{"id": 1001, "priority": "high"}],)),
        ("OrderService", "performOrderAction", ({"xsi_type": "NotAnOrderAction"}, {"query": "WHERE id=1"})),
        ("LineItemService", "getLineItemsByStatement", ({"unknown": True},)),
        ("OrderService", "createOrders", ([{"name": "first"}], "extra argument")),
        ("NetworkService", "getCurrentNetwork", ("extra argument",)),
        ("NetworkService", "getAllNetworks", ("extra argument",)),
    ],
)
def test_invalid_request_never_reaches_configured_side_effect(service, operation, args):
    client = stub_gam_client()
    held = deepcopy(client.created_objects)
    method = getattr(client.GetService(service), operation)
    effect = Mock()
    method.side_effect = effect

    with pytest.raises((ValueError, TypeError), match=f"{service}.*{operation}"):
        method(*args)

    effect.assert_not_called()
    assert client.created_objects == held


def test_invalid_update_leaves_held_line_item_unchanged():
    client = stub_gam_client(line_items=[{"id": 1001, "name": "held"}])
    before = deepcopy(client.line_items)

    with pytest.raises((ValueError, TypeError)):
        client.GetService("LineItemService").updateLineItems([{"id": 1001, "name": "changed", "priority": "high"}])

    assert client.line_items == before


@pytest.mark.parametrize("service,operation", sorted(GAM_CREATE_METHODS))
def test_invalid_batch_cannot_create_its_valid_prefix(service, operation):
    client = stub_gam_client()
    first = {
        "CreativeService": {"xsi_type": "ThirdPartyCreative", "name": "first"},
        "LineItemCreativeAssociationService": {"lineItemId": 1, "creativeId": 2},
    }.get(service, {"name": "first"})
    invalid = {**first, "notAField": True}

    with pytest.raises((ValueError, TypeError)):
        getattr(client.GetService(service), operation)([first, invalid])

    assert client.created_objects == {}


def test_unknown_service_is_explicitly_unsupported():
    with pytest.raises((ValueError, NotImplementedError), match="UnknownService"):
        stub_gam_client().GetService("UnknownService")


def test_known_but_unmodeled_operation_is_explicitly_unsupported():
    with pytest.raises((AttributeError, NotImplementedError), match="updateOrders"):
        stub_gam_client().GetService("OrderService").updateOrders([{"id": 1}])


def test_explicit_version_must_match_selected_sdk_default():
    selected = ad_manager.AdManagerClient.GetService.__defaults__[0]
    client = stub_gam_client()
    assert client.GetService("OrderService", version=selected) is client.GetService("OrderService")

    with pytest.raises(ValueError, match="version"):
        client.GetService("OrderService", version="v190001")


def test_valid_representative_calls_keep_normal_mock_recording():
    client = stub_gam_client()
    orders = client.GetService("OrderService")
    supplied = [{"name": "schema-optional business fields remain optional"}]
    order = orders.createOrders(supplied)[0]
    orders.createOrders.assert_called_once_with(supplied)
    statement = (
        ad_manager.StatementBuilder().Where("id = :orderId").WithBindVariable("orderId", order["id"]).ToStatement()
    )
    result = orders.performOrderAction({"xsi_type": "ApproveOrders"}, statement)
    assert result["numChanges"] == 1
    client.GetService("LineItemService").getLineItemsByStatement({"query": "WHERE id=1"})
    assert order["name"] == supplied[0]["name"]


@pytest.mark.parametrize(
    "service,operation,args",
    [
        ("OrderService", "createOrders", ([{"name": "order"}],)),
        ("OrderService", "performOrderAction", ({"xsi_type": "ApproveOrders"}, {"query": "WHERE id=1"})),
        ("LineItemService", "createLineItems", ([{"name": "line", "priority": 12}],)),
        ("LineItemService", "getLineItemsByStatement", ({"query": "WHERE id=1"},)),
        ("LineItemService", "updateLineItems", ([{"id": 1, "priority": 12}],)),
        ("CreativeService", "createCreatives", ([{"xsi_type": "ThirdPartyCreative", "snippet": "<div>ad</div>"}],)),
        ("CreativeService", "updateCreatives", ([{"xsi_type": "ThirdPartyCreative", "id": 1}],)),
        (
            "LineItemCreativeAssociationService",
            "createLineItemCreativeAssociations",
            ([{"lineItemId": 1, "creativeId": 2}],),
        ),
        (
            "LineItemCreativeAssociationService",
            "getLineItemCreativeAssociationsByStatement",
            ({"query": "WHERE creativeId=2"},),
        ),
        (
            "LineItemCreativeAssociationService",
            "performLineItemCreativeAssociationAction",
            ({"xsi_type": "ActivateLineItemCreativeAssociations"}, {"query": "WHERE creativeId=2"}),
        ),
        ("NetworkService", "getCurrentNetwork", ()),
        ("UserService", "getCurrentUser", ()),
        (
            "CustomTargetingService",
            "getCustomTargetingValuesByStatement",
            ({"query": "WHERE customTargetingKeyId=1 AND name='x'"},),
        ),
        (
            "CustomTargetingService",
            "createCustomTargetingValues",
            ([{"customTargetingKeyId": 1, "name": "x", "matchType": "EXACT"}],),
        ),
        (
            "ReportService",
            "runReportJob",
            (
                {
                    "reportQuery": {
                        "dimensions": ["ORDER_ID"],
                        "columns": ["AD_SERVER_IMPRESSIONS"],
                        "dateRangeType": "YESTERDAY",
                    }
                },
            ),
        ),
        ("ReportService", "getReportJobStatus", (1,)),
        ("ReportService", "getReportDownloadURL", (1, "CSV_DUMP")),
    ],
)
def test_all_modeled_operations_pack_render_and_validate_offline(service, operation, args):
    gam_wsdl.validate_request(service, operation, args, {})


def test_xsd_optional_operation_argument_remains_optional():
    gam_wsdl.validate_request("OrderService", "createOrders", (), {})


@pytest.mark.parametrize("corruption", ["hash", "version"])
def test_fixture_mismatch_names_selected_version(tmp_path, monkeypatch, corruption):
    version = gam_wsdl.selected_version()
    directory = tmp_path / version
    shutil.copytree(gam_wsdl.FIXTURE_ROOT / version, directory)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if corruption == "hash":
        (directory / "OrderService.wsdl").write_bytes(b"corrupt")
    else:
        manifest["version"] = "v190001"
        manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(gam_wsdl, "FIXTURE_ROOT", tmp_path)
    gam_wsdl._service_schema.cache_clear()
    try:
        with pytest.raises(ValueError, match=f"OrderService.*{version}"):
            gam_wsdl.validate_request("OrderService", "createOrders", ([{"name": "order"}],), {})
    finally:
        gam_wsdl._service_schema.cache_clear()


def test_unconfigured_report_answer_fails_explicitly():
    with pytest.raises(NotImplementedError, match="ReportService.getReportJobStatus"):
        stub_gam_client().GetService("ReportService").getReportJobStatus(1)


def test_offline_refresh_records_public_provenance(tmp_path, monkeypatch):
    version = gam_wsdl.selected_version()
    originals = gam_wsdl.FIXTURE_ROOT / version
    archive = tmp_path / "archive"
    archive.mkdir()
    for service in gam_wsdl.MODELED_OPERATIONS:
        filename = f"{service}.wsdl"
        (archive / filename).write_bytes((originals / filename).read_bytes() + b" \t\n\n")
    monkeypatch.setattr(gam_wsdl, "FIXTURE_ROOT", tmp_path / "fixtures")

    destination = gam_wsdl.refresh_from(archive)

    assert destination == tmp_path / "fixtures" / version
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["version"] == version
    assert {item["service"] for item in manifest["files"]} == set(gam_wsdl.MODELED_OPERATIONS)
    for item in manifest["files"]:
        assert item["url"] == f"https://ads.google.com/apis/ads/publisher/{version}/{item['service']}?wsdl"
        assert (destination / item["path"]).read_bytes() == (originals / item["path"]).read_bytes()
        raw_source = (archive / item["path"]).read_bytes()
        assert item["source_sha256"] == hashlib.sha256(raw_source).hexdigest()
        assert item["source_bytes"] == len(raw_source)
    try:
        gam_wsdl.validate_request("OrderService", "createOrders", ([{"name": "refreshed"}],), {})
    finally:
        gam_wsdl._service_schema.cache_clear()
