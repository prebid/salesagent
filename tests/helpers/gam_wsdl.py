"""Offline request validation using the installed Google SDK and its selected WSDL.

This grades schema structure, not GAM's documented or observed business rules.
In particular, an XSD-optional field remains optional here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, MagicMock

from googleads import ad_manager, common
from googleads.ad_manager import AdManagerClient
from googleads.errors import GoogleAdsServerFault
from lxml import etree
from zeep import xsd
from zeep.exceptions import Error as ZeepError
from zeep.utils import as_qname, qname_attr
from zeep.xsd.context import XmlParserContext
from zeep.xsd.elements.element import Element
from zeep.xsd.schema import Schema
from zeep.xsd.types.complex import ComplexType
from zeep.xsd.types.simple import AnySimpleType
from zeep.xsd.valueobjects import CompoundValue

FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "gam_wsdl"
SCHEMA_NS = "http://www.w3.org/2001/XMLSchema"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

# Only operations with explicitly configured stand-in behavior are supported.
MODELED_OPERATIONS = {
    "OrderService": ("createOrders", "getOrdersByStatement", "performOrderAction"),
    "LineItemService": ("createLineItems", "getLineItemsByStatement", "updateLineItems", "performLineItemAction"),
    "CreativeService": ("createCreatives", "getCreativesByStatement", "updateCreatives"),
    "LineItemCreativeAssociationService": (
        "createLineItemCreativeAssociations",
        "updateLineItemCreativeAssociations",
        "getLineItemCreativeAssociationsByStatement",
        "performLineItemCreativeAssociationAction",
    ),
    "NetworkService": ("getCurrentNetwork", "getAllNetworks"),
    "UserService": ("getCurrentUser",),
    "CustomTargetingService": (
        "getCustomTargetingValuesByStatement",
        "createCustomTargetingValues",
        "createCustomTargetingKeys",
        "getCustomTargetingKeysByStatement",
        "performCustomTargetingKeyAction",
        "performCustomTargetingValueAction",
    ),
    "ReportService": ("runReportJob", "getReportJobStatus", "getReportDownloadURL"),
}


def selected_version() -> str:
    """Use exactly the default the installed client would select."""
    # Keep the actual SDK class when the harness patches the module's constructor.
    return AdManagerClient.GetService.__defaults__[0]


def _inline_schema(source: bytes, service: str, version: str) -> Any:
    document = etree.fromstring(source, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    schema = document.find(f".//{{{SCHEMA_NS}}}schema")
    if schema is None or schema.get("targetNamespace") != f"https://www.google.com/apis/ads/publisher/{version}":
        raise ValueError(f"{service} selected version {version}: unexpected inline schema namespace")
    if document.xpath(
        ".//x:import/@schemaLocation | .//x:include/@schemaLocation | .//x:redefine/@schemaLocation | .//w:import/@location",
        namespaces={"x": SCHEMA_NS, "w": "http://schemas.xmlsoap.org/wsdl/"},
    ):
        raise ValueError(f"{service} selected version {version}: fixture closure has external schema locations")
    # Materialize namespace declarations inherited from wsdl:definitions for libxml2.
    return etree.fromstring(etree.tostring(schema))


@cache
def _service_schema(service: str, version: str) -> tuple[Any, etree.XMLSchema]:
    directory = FIXTURE_ROOT / version
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
        if manifest["version"] != version:
            raise ValueError("manifest version differs from the selected client")
        entry = next(item for item in manifest["files"] if item["service"] == service)
        path = directory / entry["path"]
        source = path.read_bytes()
        if entry["version"] != version or hashlib.sha256(source).hexdigest() != entry["sha256"]:
            raise ValueError("fixture version/hash differs from the manifest")
    except (OSError, KeyError, StopIteration, ValueError) as exc:
        raise ValueError(f"{service} selected version {version}: invalid WSDL fixture: {exc}") from exc

    schema = _inline_schema(source, service, version)

    # Local file input; only create_message is used, never a service invocation.
    # Its egress plugin needs an HTTP-header provider, but no credentials or SOAP header.
    proxy = common.ZeepServiceProxy(
        str(path),
        SimpleNamespace(GetHTTPHeaders=dict),
        ad_manager._AdManagerPacker,
        common.ProxyConfig(),
        30,
        version,
        cache=common.ZeepServiceProxy.NO_CACHE,
    )
    return proxy, etree.XMLSchema(schema)


@dataclass(frozen=True)
class DecodedBody:
    """Raw presence/type/lexical evidence accompanies the selected WSDL value."""

    service: str
    operation: str
    response: bool
    raw: bytes
    value: object
    fault: bool = False


def _message(service: str, operation: str, response: bool) -> tuple[common.ZeepServiceProxy, etree.XMLSchema, Element]:
    proxy, schema = _service_schema(service, selected_version())
    binding = proxy._method_bindings.get(operation)
    return proxy, schema, binding.output.body if response else binding.input.body


def _body_message(
    service: str, operation: str, body: etree._Element, response: bool
) -> tuple[common.ZeepServiceProxy, Element, etree._Element, bool]:
    # SOAP Body has element-only content; whitespace indentation is formatting.
    # Nonwhitespace framing, comments/entities and additional children are refused.
    if (
        body.tag != f"{{{SOAP_NS}}}Body"
        or len(body) != 1
        or body.getroottree().docinfo.doctype
        or (body.text or "").strip()
        or (body[0].tail or "").strip()
        or any(not isinstance(node.tag, str) for node in body.iter())
    ):
        raise ValueError("expected one body-only SOAP operation without framing text")
    proxy, schema, element = _message(service, operation, response)
    payload = body[0]
    fault = payload.tag == f"{{{SOAP_NS}}}Fault"
    if response and fault:
        code, message = payload.find("faultcode"), payload.find("faultstring")
        if code is None or not code.text or message is None:
            raise ValueError("incomplete SOAP fault")
        _fault_qname(code)
        detail = payload.find("detail")
        if detail is None or len(detail) != 1:
            raise ValueError("fault missing typed detail")
        element = proxy.zeep_client.get_element(f"{{{proxy._GetBindingNamespace()}}}ApiExceptionFault")
        payload = detail[0]
    if payload.tag != element.qname:
        raise ValueError("SOAP operation differs from selected WSDL element")
    schema.assertValid(payload)
    return proxy, element, payload, fault


def validate_response_body(service: str, operation: str, body: etree._Element) -> bool:
    """Share actual wrapper/detail checks with the native capture consumer."""
    return _body_message(service, operation, body, True)[3]


def _present_elements(
    value_type: ComplexType, node: etree._Element
) -> Iterator[tuple[str, Element, list[etree._Element]]]:
    """The selected type's fields in schema order, retaining every wire occurrence."""
    for name, child in value_type.elements:
        present = node.findall(child.qname)
        if present:
            yield name, child, present


def _present_value(element: Element, node: etree._Element, schema: Schema, context: XmlParserContext) -> object:
    value = element.parse(node, schema, allow_none=False, context=context)
    value_type = _node_type(element, node, schema)
    if isinstance(value_type, ComplexType):
        if value is None:
            value = value_type()
        if not isinstance(value, CompoundValue):
            raise ValueError("unsupported complex WSDL value")
        for name, child, present in _present_elements(value_type, node):
            values = [_present_value(child, item, schema, context) for item in present]
            value[name] = values if child.accepts_multiple else values[0]
    elif node.text is None:
        # Zeep parses a present empty simple element as None, erasing it on render.
        # The schema was validated first, so its real simple type decides the value.
        value = value_type.pythonvalue("")
    return value


def _wire_metadata(node: etree._Element) -> dict[str, object]:
    """Shared XML facts; prefix spelling and indentation are not values."""
    xsi = "{http://www.w3.org/2001/XMLSchema-instance}type"
    subtype = qname_attr(node, xsi)
    text = node.text or ""
    if len(node) and not text.strip():
        text = ""  # Selected schemas have element-only complex content.
    facts: dict[str, object] = {
        "$tag": node.tag,
        "$xsi_type": str(subtype) if subtype is not None else None,
        "$attributes": dict(sorted((key, value) for key, value in node.attrib.items() if key != xsi)),
        "$text": text,
        "$tail": (node.tail or "") if (node.tail or "").strip() else "",
        "$order": [child.tag for child in node],
    }
    parent = node.getparent()
    if node.tag == "faultcode" and parent is not None and parent.tag == f"{{{SOAP_NS}}}Fault":
        # SOAP1.1 section4.4 declares a QName value. Its URI binding is a fact
        # even when two peers use exactly the same lexical prefix and name.
        facts["$type"] = str(xsd.QName().qname)
        facts["$value"] = _fault_qname(node)
    return facts


def _fault_qname(node: etree._Element) -> str:
    lexical = (node.text or "").strip()
    try:
        parts = lexical.split(":")
        # Validate NCNames before Zeep's historical empty-localname fallback.
        if len(parts) > 2 or any(etree.QName(part).localname != part for part in parts):
            raise ValueError("invalid QName")
        return str(as_qname(lexical, node.nsmap))
    except (TypeError, ValueError, ZeepError):
        raise ValueError("invalid SOAP faultcode QName") from None


def _wire_shape(node: etree._Element) -> tuple[object, ...]:
    """Only QName prefix and attribute ordering are serialization equivalences."""
    facts = _wire_metadata(node)
    return facts, tuple(_wire_shape(child) for child in node)


def decode_body(service: str, operation: str, body_xml: str | bytes, *, response: bool = False) -> DecodedBody:
    """Validate before parsing; keep raw XML so defaults never become wire facts."""
    source = body_xml.encode() if isinstance(body_xml, str) else body_xml
    body = etree.fromstring(source, etree.XMLParser(resolve_entities=False, no_network=True))
    proxy, element, payload, fault = _body_message(service, operation, body, response)
    value = _present_value(
        element, payload, proxy.zeep_client.wsdl.types, XmlParserContext(settings=proxy.zeep_client.settings)
    )
    return DecodedBody(service, operation, response, source, value, fault)


def render_body(service: str, operation: str, decoded: DecodedBody, *, response: bool = False) -> bytes:
    """Render the real WSDL value, refusing any unapproved lexical/presence loss."""
    if (service, operation, response) != (decoded.service, decoded.operation, decoded.response):
        raise ValueError("decoded SOAP operation identity differs")
    original = etree.fromstring(decoded.raw, etree.XMLParser(resolve_entities=False, no_network=True))
    _, element, _, fault = _body_message(service, operation, original, response)
    if fault != decoded.fault:
        raise ValueError("decoded SOAP outcome differs")
    if fault:
        body = deepcopy(original)
        detail = body[0].find("detail")
        detail.remove(detail[0])
        element.render(detail, decoded.value)
    else:
        body = etree.Element(f"{{{SOAP_NS}}}Body", nsmap=original.nsmap)
        element.render(body, decoded.value)
    _body_message(service, operation, body, response)
    if _wire_shape(body) != _wire_shape(original):
        raise ValueError("lossy WSDL body roundtrip")
    return etree.tostring(body)


def render_outcome(service: str, operation: str, outcome: object) -> DecodedBody:
    """Render an independent actual result without borrowing captured defaults.

    A detached fault detail lacks an independent outer SOAP code and is refused.
    Native fault ancestors may supply their own real Body, never its headers.
    Unrepresentable presence or scalar coercion is a fidelity failure.
    """
    if isinstance(outcome, GoogleAdsServerFault):
        document = outcome.document
        if not isinstance(document, etree._Element):
            raise ValueError("fault has no independent SOAP document")
        body = next((node for node in document.iterancestors() if node.tag == f"{{{SOAP_NS}}}Body"), None)
        if body is None:
            raise ValueError("detached fault detail has no independent SOAP Body")
        # Native Zeep keeps detail attached to its actual Body. Copy only Body,
        # never Header, and never reconstruct faultcode from the SDK message.
        decoded = decode_body(service, operation, etree.tostring(body), response=True)
        if not decoded.fault:
            raise ValueError("actual fault document does not contain a SOAP fault")
        return decoded
    proxy, _, element = _message(service, operation, True)
    if (
        operation.endswith("ByStatement")
        and isinstance(outcome, Mapping)
        and outcome == {"totalResultSetSize": 0, "startIndex": 0, "results": []}
    ):
        # A complete empty page has zero WSDL result occurrences. The SDK
        # exposes its repeated member as [], while GAM sends only the two counts.
        outcome = {name: value for name, value in outcome.items() if name != "results"}
    parameters = element.type.elements
    if len(parameters) != 1:
        raise ValueError("response does not have one selected WSDL result field")
    fields = {parameters[0][0]: outcome}
    try:
        packed = proxy._PackArgumentsHelper(element, fields, False)
        body = etree.Element(f"{{{SOAP_NS}}}Body", nsmap={"soap": SOAP_NS})
        element.render(body, packed)
        decoded = decode_body(service, operation, etree.tostring(body), response=True)
    except (LookupError, TypeError, ValueError, ZeepError, etree.LxmlError):
        raise ValueError(f"{service}.{operation}: outcome type/presence fidelity failure") from None
    _outcome_fidelity(element, body[0], fields, proxy.zeep_client.wsdl.types)
    return decoded


def _node_type(element: Element, node: etree._Element, schema: Schema) -> ComplexType | AnySimpleType:
    subtype = qname_attr(node, "{http://www.w3.org/2001/XMLSchema-instance}type")
    value_type = schema.get_type(subtype) if subtype is not None else element.type
    if not isinstance(value_type, (ComplexType, AnySimpleType)):
        raise ValueError("unsupported selected WSDL value type")
    return value_type


def _outcome_fidelity(element: Element, node: etree._Element, original: object, schema: Schema) -> None:
    """The real packer may coerce; such loss is refused, not normalized away."""
    value_type = _node_type(element, node, schema)
    if not isinstance(value_type, ComplexType):
        actual = value_type.pythonvalue(node.text or "")
        if type(actual) is not type(original) or actual != original:
            raise ValueError(f"{element.name}: scalar type/coercion fidelity failure")
        return
    if isinstance(original, CompoundValue):
        fields: Mapping[str, object] = original.__values__
    elif isinstance(original, Mapping) and all(isinstance(key, str) for key in original):
        fields = original
    else:
        raise ValueError(f"{element.name}: complex type fidelity failure")
    present = {name: (child, rows) for name, child, rows in _present_elements(value_type, node)}
    if set(fields) - {"xsi_type"} != set(present):
        raise ValueError(f"{element.name}: field presence fidelity failure")
    for name, (child, rows) in present.items():
        value = fields[name]
        if child.accepts_multiple:
            if not isinstance(value, (list, tuple)) or len(rows) != len(value):
                raise ValueError(f"{name}: ordered occurrence presence fidelity failure")
            for row, item in zip(rows, value, strict=True):
                _outcome_fidelity(child, row, item, schema)
        else:
            _outcome_fidelity(child, rows[0], value, schema)


def wire_value(decoded: DecodedBody) -> dict[str, object]:
    """Present semantic field keys, ordered repeated fields and typed wire values.

    Reserved node metadata is $tag/$type/$xsi_type/$attributes/$text/$tail/$order;
    simple values additionally carry $value. No parsed defaults become fields.
    """
    render_body(decoded.service, decoded.operation, decoded, response=decoded.response)
    body = etree.fromstring(decoded.raw, etree.XMLParser(resolve_entities=False, no_network=True))
    proxy, element, payload, _ = _body_message(decoded.service, decoded.operation, body, decoded.response)
    return _wire_value(body, proxy.zeep_client.wsdl.types, payload, element)


def _wire_value(
    node: etree._Element, schema: Schema, payload: etree._Element, element: Element | None
) -> dict[str, object]:
    # SOAP wrapper fields have no selected service XSD type. Their exact raw
    # text/attributes remain facts, without inventing Python scalar types.
    typed = element if node is payload else None
    value_type = _node_type(typed, node, schema) if typed is not None else None
    result = _wire_metadata(node)
    result["$type"] = (
        str(value_type.qname) if value_type is not None and value_type.qname is not None else result.get("$type")
    )
    if isinstance(value_type, ComplexType):
        for name, child, rows in _present_elements(value_type, node):
            values = [_wire_value(row, schema, row, child) for row in rows]
            result[name] = values if child.accepts_multiple else values[0]
    elif value_type is not None:
        result["$value"] = value_type.pythonvalue(node.text or "")
    else:
        names: dict[str, str] = {}
        for child in node:
            name = etree.QName(child).localname
            if name in names:
                raise ValueError("unsupported ambiguous SOAP wrapper field")
            names[name] = child.tag
            result[name] = _wire_value(child, schema, payload, element)
    return result


def _request_fields(node: etree._Element, value: CompoundValue) -> dict[str, object]:
    value_type = value._xsd_type
    if not isinstance(value_type, ComplexType):
        raise ValueError("request has no selected complex type")
    fields: dict[str, object] = {}
    subtype = qname_attr(node, "{http://www.w3.org/2001/XMLSchema-instance}type")
    if subtype is not None:
        fields["xsi_type"] = subtype.localname
    for name, child, present in _present_elements(value_type, node):
        actual = value[name]
        if child.accepts_multiple:
            if not isinstance(actual, list):
                raise ValueError("repeated request field is not an ordered list")
            fields[name] = [_request_value(item, part) for item, part in zip(present, actual, strict=True)]
        else:
            fields[name] = _request_value(present[0], actual)
    return fields


def _request_value(node: etree._Element, value: object) -> object:
    return _request_fields(node, value) if isinstance(value, CompoundValue) else value


def request_arguments(decoded: DecodedBody) -> tuple[object, ...]:
    """Convert only present fields, and prove fidelity through the actual SDK packer."""
    if decoded.response or decoded.fault or not isinstance(decoded.value, CompoundValue):
        raise ValueError("replay requires a decoded request")
    # This first check rejects mutations, lexical loss and unsupported raw shapes.
    render_body(decoded.service, decoded.operation, decoded)
    original = etree.fromstring(decoded.raw, etree.XMLParser(resolve_entities=False, no_network=True))
    _, element, payload, _ = _body_message(decoded.service, decoded.operation, original, False)
    fields = _request_fields(payload, decoded.value)
    args = tuple(fields.get(name, xsd.SkipValue) for name, _ in element.type.elements)
    body = validate_request(decoded.service, decoded.operation, args, {})
    _body_message(decoded.service, decoded.operation, body, False)
    if _wire_shape(body) != _wire_shape(original):
        raise ValueError("lossy SDK request conversion")
    return args


def validate_request(service: str, operation: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> etree._Element:
    """Return the SDK-packed, schema-validated body before any stand-in executes."""
    version = selected_version()
    try:
        proxy, schema = _service_schema(service, version)
        parameters = proxy.zeep_client.get_element(f"{{{proxy._GetBindingNamespace()}}}{operation}").type.elements
        # Google's packing zips arguments and parameters, silently dropping extras.
        if kwargs or len(args) > len(parameters):
            raise ValueError(
                f"expected at most {len(parameters)} positional arguments, got {len(args)} and {len(kwargs)} keywords"
            )
        packed = proxy._PackArguments(operation, args)
        envelope = proxy.zeep_client.create_message(proxy.zeep_client.service, operation, *packed)
        body = envelope.find(f"{{{SOAP_NS}}}Body")
        if body is None:
            raise ValueError("SDK packing produced no SOAP body")
        schema.assertValid(body[0])
        return body
    except (LookupError, TypeError, ValueError, ZeepError, etree.LxmlError) as exc:
        raise ValueError(f"{service}.{operation} selected version {version}: {exc}") from exc


def _render_fault(service: str, subtype: str, fields: dict[str, object]) -> GoogleAdsServerFault:
    """Render a generated SDK error through the service's actual fault schema."""
    version = selected_version()
    try:
        proxy, schema = _service_schema(service, version)
        namespace = proxy._GetBindingNamespace()
        error_type = proxy.zeep_client.get_type(f"{{{namespace}}}{subtype}")
        error = error_type(**fields)
        fault_element = proxy.zeep_client.get_element(f"{{{namespace}}}ApiExceptionFault")
        value = fault_element(errors=[error])
        root = etree.Element("detail")
        fault_element.render(root, value)
        schema.assertValid(root[0])
    except (LookupError, TypeError, ValueError, ZeepError, etree.LxmlError) as exc:
        raise ValueError(f"{service} injected fault {subtype} selected version {version}: {exc}") from exc
    return GoogleAdsServerFault(
        root, errors=value.errors, message=f"[{fields.get('errorString')} @ {fields.get('fieldPath')}]"
    )


def validated_fault(
    service: str, reason: str, *, field_path: str = "", trigger: str | None = None
) -> GoogleAdsServerFault:
    """An explicitly injected SDK fault whose subtype/reason belongs to this WSDL."""
    try:
        subtype, code = reason.split(".")
    except ValueError as exc:
        raise ValueError(f"{service} injected fault {reason} selected version {selected_version()}: {exc}") from exc
    fields: dict[str, object] = {"reason": code, "fieldPath": field_path, "errorString": reason}
    if trigger is not None:
        fields["trigger"] = trigger
    return _render_fault(service, subtype, fields)


def validated_order_name_conflict(*, field_path: str, trigger: str) -> GoogleAdsServerFault:
    """Observed b9a59d93: UniqueError has only ApiError fields, no reason enum."""
    return _render_fault(
        "OrderService",
        "UniqueError",
        {"fieldPath": field_path, "trigger": trigger, "errorString": "UniqueError.NOT_UNIQUE"},
    )


class _ValidatedCall(MagicMock):
    """Keep mock controls/assertions while preventing side_effect from bypassing validation."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        configured = self.__dict__.get("_gam_operation")
        if configured is not None:
            service, operation = configured
            validate_request(service, operation, args, kwargs)
            if self.side_effect is None and self._mock_return_value is DEFAULT:
                raise NotImplementedError(f"{service}.{operation} has no configured stand-in answer")
        return super().__call__(*args, **kwargs)


def validated_service(service: str, mock: MagicMock) -> MagicMock:
    """Restrict the service surface and put schema validation ahead of each configured answer."""
    operations = MODELED_OPERATIONS[service]
    for operation in operations:
        original = getattr(mock, operation)
        method = _ValidatedCall(side_effect=original.side_effect, return_value=original._mock_return_value)
        method.__dict__["_gam_operation"] = (service, operation)
        setattr(mock, operation, method)
    mock.mock_add_spec(operations, spec_set=True)
    return mock


def _normalized_wsdl(source: bytes) -> bytes:
    """Apply the repository's whitespace/final-newline convention to metadata text."""
    return b"\n".join(line.rstrip() for line in source.rstrip().splitlines()) + b"\n"


def refresh_from(archive: Path) -> Path:
    """Refresh selected-version fixtures from an already downloaded public WSDL archive."""
    version = selected_version()
    files = []
    payloads = []
    for service in MODELED_OPERATIONS:
        filename = f"{service}.wsdl"
        raw_source = (archive / filename).read_bytes()
        source = _normalized_wsdl(raw_source)
        schema = _inline_schema(source, service, version)
        etree.XMLSchema(schema)
        files.append(
            {
                "service": service,
                "version": version,
                "url": f"https://ads.google.com/apis/ads/publisher/{version}/{service}?wsdl",
                "path": filename,
                "bytes": len(source),
                "sha256": hashlib.sha256(source).hexdigest(),
                "source_bytes": len(raw_source),
                "source_sha256": hashlib.sha256(raw_source).hexdigest(),
                "target_namespace": schema.get("targetNamespace"),
                "imports": [],
            }
        )
        payloads.append((filename, source))
    destination = FIXTURE_ROOT / version
    destination.mkdir(parents=True, exist_ok=True)
    for filename, source in payloads:
        (destination / filename).write_bytes(source)
    manifest = {
        "version": version,
        "source_kind": "Public WSDL metadata archive; no authenticated SOAP",
        "files": files,
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    _service_schema.cache_clear()
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh GAM WSDL fixtures from a local public metadata archive")
    parser.add_argument("--refresh-from", type=Path, required=True)
    print(refresh_from(parser.parse_args().refresh_from))
