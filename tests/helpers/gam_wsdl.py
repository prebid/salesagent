"""Offline request validation using the installed Google SDK and its selected WSDL.

This grades schema structure, not GAM's documented or observed business rules.
In particular, an XSD-optional field remains optional here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, MagicMock

from googleads import ad_manager, common
from googleads.ad_manager import AdManagerClient
from googleads.errors import GoogleAdsServerFault
from lxml import etree
from zeep.exceptions import Error as ZeepError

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


def validate_request(service: str, operation: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
    """Pack/render the real request and validate its body before any mock executes."""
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
        schema.assertValid(body[0])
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
