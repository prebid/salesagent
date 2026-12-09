"""Shared native SDK/TLS capture probes; these helpers are not collected tests.

Scripted SOAP replies grade instrumentation, never live GAM business laws.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path

from lxml import etree
from zeep.xsd.valueobjects import CompoundValue

from tests.helpers.gam_capture import CapturedOperation, capture_scope, read_capture
from tests.helpers.gam_wsdl import (
    FIXTURE_ROOT,
    SOAP_NS,
    _service_schema,
    decode_body,
    render_body,
    selected_version,
    validated_order_name_conflict,
)
from tests.helpers.local_http_origin import LocalOrigin, OriginResponse
from tests.helpers.tls_material import load_gen_test_tls

REPO = Path(__file__).resolve().parents[2]
HTTP_SECRET = "capture-http-credential-sentinel"
SOAP_SECRET = "capture-soap-header-sentinel"

CLIENT = """
import json, sys
from datetime import datetime, timedelta
from googleads import ad_manager, common, oauth2
from src.core.config import get_settings
from src.core.logging_config import setup_structured_logging

setup_structured_logging()
client = ad_manager.AdManagerClient(
    oauth2.GoogleAccessTokenClient('capture-http-credential-sentinel', datetime.now() + timedelta(hours=1)),
    'capture-probe', network_code='capture-soap-header-sentinel',
    cache=common.ZeepServiceProxy.NO_CACHE,
)
service = client.GetService(sys.argv[2], server=sys.argv[1])
"""

PROBE = (
    CLIENT
    + """
# The SDK emits its ordinary SOAP logs here without doing HTTP.
service.zeep_client.create_message(service.zeep_client.service, 'getCurrentNetwork',
                                 _soapheaders=service._GetZeepFormattedSOAPHeaders())
result = [int(service.getCurrentNetwork()['id']) for _ in range(2)]
print(json.dumps({'actual_sdk_results': result, 'structured_logging': get_settings().structured_logging}))
"""
)


def _envelope(service: str):
    proxy, _ = _service_schema(service, selected_version())
    envelope = etree.Element(f"{{{SOAP_NS}}}Envelope", nsmap={"soap": SOAP_NS})
    header = etree.SubElement(envelope, f"{{{SOAP_NS}}}Header")
    element = proxy.zeep_client.get_element(f"{{{proxy._GetBindingNamespace()}}}ResponseHeader")
    element.render(header, element(requestId=SOAP_SECRET, responseTime=1))
    body = etree.SubElement(envelope, f"{{{SOAP_NS}}}Body")
    return envelope, body


def _reply(
    identifier: int, *, service: str = "NetworkService", operation: str = "getCurrentNetwork", value: object = None
) -> bytes:
    proxy, schema = _service_schema(service, selected_version())
    envelope, body = _envelope(service)
    element = proxy.zeep_client.get_element(f"{{{proxy._GetBindingNamespace()}}}{operation}Response")
    element.render(
        body, element(rval=value if value is not None else {"id": identifier, "timeZone": "UTC", "currencyCode": "USD"})
    )
    schema.assertValid(body[0])
    return etree.tostring(envelope)


def _program(
    origin, *, service: str = "NetworkService", responses: Sequence[tuple[int, bytes] | OriginResponse] = ()
) -> None:
    version = selected_version()
    # The existing loader checks the manifest/hash before this test serves its copy.
    _service_schema(service, version)
    wsdl = etree.parse(str(FIXTURE_ROOT / version / f"{service}.wsdl"))
    for address in wsdl.findall(".//{http://schemas.xmlsoap.org/wsdl/soap/}address"):
        address.set("location", f"{origin.base_url}/apis/ads/publisher/{version}/{service}")
    origin.respond_in_sequence(
        [(200, etree.tostring(wsdl)), *(responses or [(200, _reply(8123)), (200, _reply(8456))])],
        content_type="text/xml",
    )


def _run_probe(
    origin,
    report: Path,
    *,
    production: bool = False,
    program: str = PROBE,
    service: str = "NetworkService",
    hook: bool = True,
    ca_bundle: Path | None = None,
    arguments: Sequence[str] = (),
    writer_id: str = "probe",
    manage_scope: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "SUITE_REPORT_DIR": str(report),
        "PYTHONPATH": f"{REPO / 'tests/fixtures/gam_capture_bootstrap'}{os.pathsep}{REPO}" if hook else str(REPO),
        "REQUESTS_CA_BUNDLE": str(ca_bundle or load_gen_test_tls().COMBINED_CERT),
        "ENVIRONMENT": "production" if production else "development",
        "PRODUCTION": "false",
        "GAM_CAPTURE_WRITER_ID": writer_id,
    }
    env.pop("FLY_APP_NAME", None)
    with capture_scope(report, "tls-probe", writer_id="probe", argv0="-c") if hook and manage_scope else nullcontext():
        try:
            # Includes cold Python/app/WSDL startup and exit sealing, not just HTTP.
            return subprocess.run(
                [sys.executable, "-c", program, origin.base_url, service, *arguments],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=True,
            )
        except subprocess.TimeoutExpired:
            # TimeoutExpired includes the command and captured output: neither is
            # safe to print. Progress is counts only, never headers, bodies or IDs.
            raise AssertionError(
                f"Native GAM probe exceeded 120s: {json.dumps(_probe_progress(origin, report))}"
            ) from None


def _probe_progress(origin: LocalOrigin, report: Path) -> dict[str, object]:
    methods = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
    progress: dict[str, object] = {
        "origin_methods": dict(
            Counter(request.method if request.method in methods else "other" for request in origin.requests)
        ),
        "seal_files": len(list((report / "gam-capture/seals").glob("*.json"))),
    }
    try:
        records = _records(report)
    except (OSError, ValueError):
        progress["capture_events"] = "unreadable"
    else:
        events = {"installed", "request", "http", "response", "failure"}
        progress["capture_events"] = dict(
            Counter(
                row["event"]
                if isinstance(row, dict) and isinstance(row.get("event"), str) and row["event"] in events
                else "other"
                for row in records
            )
        )
    return progress


def _records(report: Path) -> list[dict]:
    return [
        json.loads(line) for path in (report / "gam-capture").glob("*.jsonl") for line in path.read_text().splitlines()
    ]


def _assert_private(result: subprocess.CompletedProcess[str], report: Path) -> None:
    retained = result.stdout + result.stderr + json.dumps(_records(report))
    assert HTTP_SECRET not in retained and SOAP_SECRET not in retained


def _native_reasonless_fault(local_origin_tls, tmp_path: Path, *, code_namespace: str = SOAP_NS) -> CapturedOperation:
    refusal = validated_order_name_conflict(field_path="[0].name", trigger="owned-name")
    envelope, body = _envelope("OrderService")
    fault = etree.SubElement(body, f"{{{SOAP_NS}}}Fault")
    code = "soap:Server" if code_namespace == SOAP_NS else "kind:Server"
    namespaces = {} if code_namespace == SOAP_NS else {"kind": code_namespace}
    etree.SubElement(fault, "faultcode", nsmap=namespaces).text = code
    etree.SubElement(fault, "faultstring").text = "UniqueError.NOT_UNIQUE"
    fault.append(refusal.document)
    _program(local_origin_tls, service="OrderService", responses=[(500, etree.tostring(envelope))])
    before_posts = len([request for request in local_origin_tls.requests if request.method == "POST"])
    program = (
        CLIENT
        + """
from googleads.errors import GoogleAdsServerFault
try:
    service.createOrders([{'name':'owned-name','advertiserId':123,'traffickerId':456}])
except GoogleAdsServerFault as fault:
    assert fault.errors[0]._xsd_type.name == 'UniqueError'
    assert 'reason' not in fault.errors[0].__values__
    print('actual-native-reasonless-fault')
else:
    raise AssertionError('native fault was swallowed')
"""
    )
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, service="OrderService", program=program)
    assert "actual-native-reasonless-fault" in result.stdout
    assert "googleads.soap" in result.stderr and "Error summary" in result.stderr
    (observed,) = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert observed.fault and "UniqueError" in observed.response_body
    assert "reason>" not in observed.response_body
    assert len([r for r in local_origin_tls.requests if r.method == "POST"]) == before_posts + 1
    _assert_private(result, report)

    decoded = decode_body("OrderService", "createOrders", observed.response_body, response=True)
    restored = etree.fromstring(render_body("OrderService", "createOrders", decoded, response=True))
    assert restored[0].tag == f"{{{SOAP_NS}}}Fault"
    assert restored.find(".//faultcode").text == code
    assert restored.find(".//faultstring").text == "UniqueError.NOT_UNIQUE"
    errors = restored.findall(".//{*}errors")
    assert len(errors) == 1 and errors[0].get("{http://www.w3.org/2001/XMLSchema-instance}type").endswith(
        ":UniqueError"
    )
    assert errors[0].find("{*}reason") is None
    assert isinstance(decoded.value, CompoundValue)
    assert decoded.value.errors[0]._xsd_type.name == "UniqueError"
    assert "reason" not in decoded.value.errors[0].__values__

    return observed


def _codec_sequence(
    origin, report: Path, service: str, calls: Sequence[tuple[str, Sequence[object], object]]
) -> list[CapturedOperation]:
    """Use the same real SDK/TLS path for one call or a sequential trace."""
    _program(
        origin,
        service=service,
        responses=[
            (200, _reply(0, service=service, operation=operation, value=reply)) for operation, _, reply in calls
        ],
    )
    result = _run_probe(
        origin,
        report,
        service=service,
        program=CLIENT
        + "\nfor operation, args in json.loads(sys.argv[3]):\n    getattr(service, operation)(*args)"
        + "\nprint('native-codec-completed')",
        arguments=[json.dumps([(operation, args) for operation, args, _ in calls])],
    )
    assert "native-codec-completed" in result.stdout
    assert len([request for request in origin.requests if request.method == "POST"]) == len(calls)
    _assert_private(result, report)
    observed = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert len(observed) == len(calls)
    return observed


def _codec_exchange(
    origin, report: Path, service: str, operation: str, args: Sequence[object], reply: object
) -> CapturedOperation:
    (observed,) = _codec_sequence(origin, report, service, [(operation, args, reply)])
    return observed
