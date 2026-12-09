"""Independent response rendering below buyer BDD, using the native SDK/TLS harness.

Original peer XML assertions do not use the renderer or wire-value projection.
Scripted TLS grades instrumentation; it establishes no live GAM business law.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from lxml import etree

from scripts.audit.compare_payloads import value_differences
from tests.helpers.gam_capture import CapturedOperation, read_capture
from tests.helpers.gam_wsdl import (
    SOAP_NS,
    _service_schema,
    decode_body,
    render_outcome,
    selected_version,
    validated_order_name_conflict,
    wire_value,
)
from tests.integration._gam_capture_helpers import (
    CLIENT,
    _assert_private,
    _codec_exchange,
    _native_reasonless_fault,
    _program,
    _run_probe,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


def _values(observed: CapturedOperation, target: object) -> tuple[dict[str, object], dict[str, object]]:
    native = decode_body(observed.service, observed.operation, observed.response_body, response=True)
    actual = render_outcome(observed.service, observed.operation, target)
    return wire_value(native), wire_value(actual)


@pytest.fixture
def native_user(local_origin_tls, tmp_path: Path):
    value = {"id": 0, "name": "", "isActive": False}
    observed = _codec_exchange(local_origin_tls, tmp_path / "user", "UserService", "getCurrentUser", [], value)
    original = etree.fromstring(observed.response_body.encode())
    assert [(etree.QName(node).localname, node.text or "") for node in original[0][0]] == [
        ("id", "0"),
        ("name", ""),
        ("isActive", "false"),
    ]
    assert original.find(".//{*}email") is None
    return observed, value


def test_actual_success_keeps_full_wrapper_types_and_presence(native_user) -> None:
    observed, value = native_user
    native, actual = _values(observed, value)
    assert value_differences(native, actual) == []
    user = actual["getCurrentUserResponse"]["rval"]
    assert user["id"]["$value"] == 0 and type(user["id"]["$value"]) is int
    assert user["isActive"]["$value"] is False
    assert user["name"]["$value"] == "" and "email" not in user
    assert user["isActive"]["$type"] == "{http://www.w3.org/2001/XMLSchema}boolean"


@pytest.mark.parametrize("field,value", [("isActive", 0), ("id", "0"), ("name", None), ("name", [])])
def test_actual_target_coercion_or_unrepresentable_null_is_refused(native_user, field: str, value: object) -> None:
    observed, original = native_user
    peer = etree.fromstring(observed.response_body.encode())
    assert peer.find(".//{*}isActive").text == "false"
    target = {**original, field: value}
    with pytest.raises(ValueError, match="fidelity|type|presence|coerc"):
        render_outcome("UserService", "getCurrentUser", target)
    assert original["isActive"] is False and original["name"] == ""


@pytest.mark.parametrize("drift", ["notes", "missing", "empty", "order"])
def test_notes_presence_and_array_order_drift_has_semantic_paths(local_origin_tls, tmp_path: Path, drift: str) -> None:
    original = {
        "totalResultSetSize": 2,
        "startIndex": 0,
        "results": [
            {"id": 8123, "name": "first", "notes": "peer-note"},
            {"id": 8456, "name": "second", "notes": "second-note"},
        ],
    }
    observed = _codec_exchange(
        local_origin_tls, tmp_path / "orders", "OrderService", "getOrdersByStatement", [{"query": ""}], original
    )
    peer = etree.fromstring(observed.response_body.encode())
    assert [node.text for node in peer.findall(".//{*}results/{*}id")] == ["8123", "8456"]
    assert [node.text for node in peer.findall(".//{*}results/{*}notes")] == ["peer-note", "second-note"]
    target = deepcopy(original)
    if drift == "order":
        target["results"].reverse()
        field = "id"
    elif drift == "missing":
        target["results"][0].pop("notes")
        field = "notes"
    else:
        target["results"][0]["notes"] = "target-note" if drift == "notes" else ""
        field = "notes"
    native, actual = _values(observed, target)
    differences = value_differences(native, actual)
    prefix = ("getOrdersByStatementResponse", "rval", "results", 0, field)
    assert differences and any(path[: len(prefix)] == prefix for path, _, _ in differences)
    assert original["results"][0]["notes"] == "peer-note"


def test_selected_response_subtype_is_retained(local_origin_tls, tmp_path: Path) -> None:
    proxy, _ = _service_schema("CreativeService", selected_version())
    creative_type = proxy.zeep_client.get_type(f"{{{proxy._GetBindingNamespace()}}}ImageRedirectCreative")
    observed = _codec_exchange(
        local_origin_tls,
        tmp_path / "creative",
        "CreativeService",
        "getCreativesByStatement",
        [{"query": ""}],
        {"results": [creative_type(id=8123, name="peer-creative")]},
    )
    peer = etree.fromstring(observed.response_body.encode())
    row = peer.find(".//{*}results")
    assert row.get("{http://www.w3.org/2001/XMLSchema-instance}type").endswith(":ImageRedirectCreative")
    target = {"results": [{"xsi_type": "ImageRedirectCreative", "id": 8123, "name": "peer-creative"}]}
    native, actual = _values(observed, target)
    assert value_differences(native, actual) == []
    assert actual["getCreativesByStatementResponse"]["rval"]["results"][0]["$xsi_type"].endswith(
        "}ImageRedirectCreative"
    )


def test_schema_string_ids_keep_their_lexical_value(local_origin_tls, tmp_path: Path) -> None:
    # Selected LineItemService: AdUnitTargeting.adUnitId is string, not long.
    target = {
        "results": [{"id": 8123, "targeting": {"inventoryTargeting": {"targetedAdUnits": [{"adUnitId": "0007"}]}}}]
    }
    observed = _codec_exchange(
        local_origin_tls, tmp_path / "ad-unit", "LineItemService", "getLineItemsByStatement", [{"query": ""}], target
    )
    peer = etree.fromstring(observed.response_body.encode())
    assert peer.find(".//{*}adUnitId").text == "0007"
    assert peer.find(".//{*}results/{*}id").text == "8123"
    native, actual = _values(observed, target)
    assert value_differences(native, actual) == []
    line = actual["getLineItemsByStatementResponse"]["rval"]["results"][0]
    identifier = line["targeting"]["inventoryTargeting"]["targetedAdUnits"][0]["adUnitId"]
    assert identifier["$type"] == "{http://www.w3.org/2001/XMLSchema}string"
    assert identifier["$value"] == identifier["$text"] == "0007"
    assert line["id"]["$type"] == "{http://www.w3.org/2001/XMLSchema}long"
    assert type(line["id"]["$value"]) is int


def test_a_complete_zero_result_association_page_has_no_result_elements(local_origin_tls, tmp_path: Path) -> None:
    service, operation = "LineItemCreativeAssociationService", "getLineItemCreativeAssociationsByStatement"
    counts = {"totalResultSetSize": 0, "startIndex": 0}
    observed = _codec_exchange(local_origin_tls, tmp_path, service, operation, [{"query": ""}], counts)
    assert etree.fromstring(observed.response_body.encode()).find(".//{*}results") is None
    target = {**counts, "results": []}
    native, actual = _values(observed, target)
    assert value_differences(native, actual) == []
    assert target["results"] == []
    for invalid in ({"results": []}, {**target, "totalResultSetSize": 1}, {**target, "startIndex": 1}):
        with pytest.raises(ValueError, match="presence|fidelity"):
            render_outcome(service, operation, invalid)


def test_one_empty_complex_occurrence_is_not_an_empty_array(local_origin_tls, tmp_path: Path) -> None:
    observed = _codec_exchange(
        local_origin_tls,
        tmp_path / "empty-order",
        "OrderService",
        "getOrdersByStatement",
        [{"query": ""}],
        {"results": [{}]},
    )
    peer = etree.fromstring(observed.response_body.encode())
    assert len(peer.findall(".//{*}results")) == 1 and len(peer.find(".//{*}results")) == 0
    native, actual = _values(observed, {"results": [{}]})
    assert value_differences(native, actual) == []
    assert len(actual["getOrdersByStatementResponse"]["rval"]["results"]) == 1
    with pytest.raises(ValueError, match="presence|fidelity"):
        render_outcome("OrderService", "getOrdersByStatement", {"results": []})


def test_detached_target_fault_detail_is_preserved_and_full_envelope_refused(local_origin_tls, tmp_path: Path) -> None:
    observed = _native_reasonless_fault(local_origin_tls, tmp_path)
    peer = etree.fromstring(observed.response_body.encode())
    assert peer.find(".//faultcode").text == "soap:Server"
    target = validated_order_name_conflict(field_path="[0].name", trigger="independent-target-name")
    before = etree.tostring(target.document)
    assert target.document.tag == "detail" and target.document.getparent() is None
    assert "reason" not in target.errors[0].__values__
    with pytest.raises(ValueError, match="independent.*SOAP|outer.*fault|detached"):
        render_outcome("OrderService", "createOrders", target)
    assert etree.tostring(target.document) == before
    assert target.errors[0].trigger == "independent-target-name"


def test_actual_native_fault_uses_its_own_body_ancestors(local_origin_tls, tmp_path: Path) -> None:
    # Reuse the already-asserted native fault peer, never a stand-in answer.
    first = _native_reasonless_fault(local_origin_tls, tmp_path / "original")
    original = etree.fromstring(first.response_body.encode())
    assert original.find(".//faultcode").text == "soap:Server"
    assert original.find(".//{*}fieldPath").text == "[0].name"
    envelope = etree.Element(f"{{{SOAP_NS}}}Envelope", nsmap={"soap": SOAP_NS})
    envelope.append(original)
    _program(local_origin_tls, service="OrderService", responses=[(500, etree.tostring(envelope))])
    report, output = tmp_path / "fault-target", tmp_path / "rendered.xml"
    program = (
        CLIENT
        + """
from pathlib import Path
from googleads.errors import GoogleAdsServerFault
from tests.helpers.gam_wsdl import render_outcome
try:
    service.createOrders([{'name':'owned-name','advertiserId':123,'traffickerId':456}])
except GoogleAdsServerFault as fault:
    assert fault.document.tag == 'detail'
    assert fault.document.getparent().find('faultcode').text == 'soap:Server'
    print('actual-native-fault-ancestors', flush=True)
    try:
        rendered = render_outcome('OrderService', 'createOrders', fault)
    except NotImplementedError:
        Path(sys.argv[3]+'.json').write_text(json.dumps({'subject_failure':'NotImplementedError'}))
    else:
        Path(sys.argv[3]).write_bytes(rendered.raw)
        Path(sys.argv[3]+'.json').write_text(json.dumps({'subject_failure':None}))
else:
    raise AssertionError('native fault was swallowed')
"""
    )
    result = _run_probe(local_origin_tls, report, service="OrderService", program=program, arguments=[str(output)])
    assert "actual-native-fault-ancestors" in result.stdout
    _assert_private(result, report)
    (observed,) = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert observed.fault and observed.http_status == 500
    status = json.loads(Path(str(output) + ".json").read_text())
    assert status["subject_failure"] is None, status
    actual = etree.fromstring(output.read_bytes())
    assert actual.tag == f"{{{SOAP_NS}}}Body"
    assert actual.find(".//faultcode").text == "soap:Server"
    assert actual.find(".//{*}reason") is None
    assert etree.tostring(actual, method="c14n") == etree.tostring(
        etree.fromstring(observed.response_body.encode()), method="c14n"
    )


def test_actual_faultcode_namespace_is_a_wire_value(local_origin_tls, tmp_path: Path) -> None:
    # SOAP1.1 section4.4: faultcode is a QName, not just its lexical text.
    values = []
    for label in ("left", "right"):
        namespace = f"urn:owned-fault:{label}"
        observed = _native_reasonless_fault(local_origin_tls, tmp_path / label, code_namespace=namespace)
        peer = etree.fromstring(observed.response_body.encode())
        code = peer.find(".//faultcode")
        assert code.text == "kind:Server" and code.nsmap["kind"] == namespace
        values.append(wire_value(decode_body("OrderService", "createOrders", observed.response_body, response=True)))
    differences = value_differences(*values)
    assert differences and any(path[:2] == ("Fault", "faultcode") for path, _, _ in differences)
    for label, value in zip(("left", "right"), values, strict=True):
        code = value["Fault"]["faultcode"]
        assert code["$type"] == "{http://www.w3.org/2001/XMLSchema}QName"
        assert code["$value"] == f"{{urn:owned-fault:{label}}}Server"
        assert code["$text"] == "kind:Server"
