"""Native SDK observation and owned readback contracts below buyer BDD.

The existing peer serves selected-WSDL values. These tests grade instrumentation,
not new GAM laws, and preserve the original HTTP/TLS/privacy witnesses.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path

import pytest
from lxml import etree

from tests.helpers.gam_capture import CaptureError, read_capture
from tests.helpers.gam_wsdl import _service_schema, decode_body, selected_version
from tests.helpers.local_http_origin import run_local_origin
from tests.helpers.tls_material import load_gen_test_tls, server_ssl_context
from tests.integration._gam_capture_helpers import (
    CLIENT,
    HTTP_SECRET,
    SOAP_SECRET,
    _assert_private,
    _program,
    _reply,
    _run_probe,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

OBSERVE = (
    CLIENT
    + """
import logging, os
from pathlib import Path
from tests.helpers.gam_capture import observe_sdk

before = int(service.getCurrentNetwork()['id'])
names = ('googleads.soap', 'zeep.transports', 'urllib3.connectionpool')
previous = {name: (logging.getLogger(name).handlers,
                   logging.getLogger(name).level,
                   logging.getLogger(name).propagate) for name in names}
during = []
failure = None
try:
    with observe_sdk(Path(os.environ['SUITE_REPORT_DIR'])/'runner',
                     'owned-readback', writer_id='census'):
        if sys.argv[3] != 'empty':
            during = [int(service.getCurrentNetwork()['id']) for _ in range(2)]
        if sys.argv[3] == 'body_error':
            raise RuntimeError('expected-body-marker')
except Exception as error:
    failure = type(error).__name__
after = int(service.getCurrentNetwork()['id'])
restored = all((logging.getLogger(name).handlers,
                logging.getLogger(name).level,
                logging.getLogger(name).propagate) == state
               for name, state in previous.items())
print(json.dumps({'before': before, 'during': during, 'after': after,
                  'failure': failure, 'restored': restored}))
"""
)


@pytest.mark.parametrize("mode", ["normal", "body_error", "empty"])
def test_support_readback_scope_preserves_native_results_and_restores_loggers(
    local_origin_tls, tmp_path: Path, mode: str
) -> None:
    count = 2 if mode == "empty" else 4
    _program(local_origin_tls, responses=[(200, _reply(identifier)) for identifier in range(1, count + 1)])
    report = tmp_path / "reports"

    result = _run_probe(local_origin_tls, report, program=OBSERVE, arguments=(mode,))

    observed = json.loads(result.stdout.splitlines()[-1])
    assert observed["before"] == 1
    outside = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert len(outside) == 2  # Native Given and cleanup ran independently of the subject.
    assert all(operation.operation == "getCurrentNetwork" for operation in outside)
    _assert_private(result, report)
    assert observed["failure"] == ("RuntimeError" if mode == "body_error" else None)
    assert observed["restored"] is True
    assert observed["after"] == count
    posts = [request for request in local_origin_tls.requests if request.method == "POST"]
    assert len(posts) == count
    if mode == "empty":
        with pytest.raises(CaptureError):
            read_capture(report / "runner", "owned-readback", writer_id="census", writer="support")
        return
    inside = read_capture(report / "runner", "owned-readback", writer_id="census", writer="support")
    assert len(inside) == 2
    assert [int(etree.fromstring(operation.response_body.encode()).find(".//{*}id").text) for operation in inside] == [
        2,
        3,
    ]
    assert observed["during"] == [2, 3]
    assert HTTP_SECRET in posts[1].headers["Authorization"]
    assert SOAP_SECRET.encode() in posts[1].body
    with pytest.raises(CaptureError):
        read_capture(report / "runner", "owned-readback", writer_id="census", writer="application")


CENSUS = (
    CLIENT
    + """
import os
from pathlib import Path
from tests.harness.gam_network import read_owned_state

services = {'OrderService': service}
origins = json.loads(sys.argv[3])
defect = sys.argv[4]
def call(name, operation, statement):
    if name not in services:
        services[name] = client.GetService(name, server=origins[name])
    return getattr(services[name], operation)(statement)
before = int(service.getOrdersByStatement({'query': 'WHERE id = 901'}).results[0].id)
failure = None
summary = None
try:
    prefix = '' if defect == 'empty_prefix' else ('owned-case%' if defect == 'bad_prefix' else 'owned-case')
    census = read_owned_state(call, prefix=prefix, advertiser_id=7,
                             given_creative_ids=(23,), recorded_creative_ids=(22,),
                             writer_created_ids={'creative': ((True,) if defect == 'invalid_id' else (24,))},
                             page_size=(0 if defect == 'invalid_page_size' else 2),
                             observation_dir=Path(os.environ['SUITE_REPORT_DIR'])/'owned')
    summary = {kind: [([row['lineItemId'], row['creativeId']] if kind == 'association'
                       else row['id']) for row in values]
               for kind, values in census.objects.items()}
    creative = next(row for row in census.objects['creative'] if row['id'] == 23)
    detail = {'aspect': creative.size.isAspectRatio,
              'subtype': creative._xsd_type.name,
              'notes': census.objects['line-item'][0].notes,
              'pages': len(census.reads),
              'native_pages': len(census.native_operations),
              'queries': [row.statement['query'] for row in census.reads]}
except Exception as error:
    failure = type(error).__name__
    detail = None
after_rows = service.getOrdersByStatement({'query': 'WHERE id = 904'}).results or []
after = int(after_rows[0].id) if after_rows else None
print(json.dumps({'before': before, 'after': after, 'failure': failure,
                  'objects': summary, 'detail': detail}))
"""
)


def _census_responses(defect: str) -> dict[str, list[tuple[int, bytes]]]:
    order_service = "OrderService"
    line_service = "LineItemService"
    association_service = "LineItemCreativeAssociationService"
    creative_service = "CreativeService"
    order_operation = "getOrdersByStatement"
    line_operation = "getLineItemsByStatement"
    association_operation = "getLineItemCreativeAssociationsByStatement"
    creative_operation = "getCreativesByStatement"
    orders = [{"id": identifier, "name": f"owned-case {identifier}", "advertiserId": 7} for identifier in (2, 1, 3)]
    lines = [
        {"id": identifier, "orderId": order, "name": "held", "notes": ""}
        for identifier, order in ((11, 1), (12, 2), (13, 3))
    ]
    proxy, _ = _service_schema(creative_service, selected_version())
    subtype = proxy.zeep_client.get_type(f"{{{proxy._GetBindingNamespace()}}}ImageRedirectCreative")
    creatives = [
        subtype(
            id=identifier,
            name=f"held {identifier}",
            advertiserId=7,
            size={"width": 300, "height": 250, "isAspectRatio": False},
            imageUrl="https://example.test/asset",
            destinationUrl="https://example.test/destination",
        )
        for identifier in (24, 21, 23, 22)
    ]
    changes = {
        "foreign_order": (orders[0], "advertiserId", 8),
        "foreign_line": (lines[0], "orderId", 999),
        "foreign_creative": (creatives[0], "advertiserId", 8),
        "unrequested_creative": (creatives[-1], "id", 25),
        "duplicate_order": (orders[1], "id", orders[0]["id"]),
    }
    if defect in changes:
        row, field, value = changes[defect]
        row[field] = value

    def page(service: str, operation: str, values: list, total: int | None, start: int = 0) -> tuple[int, bytes]:
        return 200, _reply(
            0,
            service=service,
            operation=operation,
            value={"totalResultSetSize": total, "startIndex": start, "results": values},
        )

    return {
        order_service: [
            page(order_service, order_operation, [{"id": 901}], 1),
            page(
                order_service,
                order_operation,
                [] if defect == "stalled" else orders[:1],
                None if defect == "missing_count" else 3,
                1 if defect == "wrong_start" else 0,
            ),
            page(order_service, order_operation, orders[1:], 3, 1),
            page(order_service, order_operation, [{"id": 904}], 1),
        ],
        line_service: [
            page(line_service, line_operation, lines[:2], 3),
            page(line_service, line_operation, lines[2:], 3, 2),
        ],
        association_service: [
            page(association_service, association_operation, [{"lineItemId": 11, "creativeId": 21}], 1)
        ],
        creative_service: [
            page(creative_service, creative_operation, creatives[:2], 4),
            page(creative_service, creative_operation, creatives[2:], 4, 2),
        ],
    }


@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "missing_count",
        "stalled",
        "wrong_start",
        "foreign_order",
        "foreign_line",
        "foreign_creative",
        "unrequested_creative",
        "duplicate_order",
        "invalid_id",
        "empty_prefix",
        "bad_prefix",
        "invalid_page_size",
    ],
)
def test_raw_owned_census_retains_given_orphans_short_pages_and_wire_order(
    local_origin_tls, tmp_path: Path, defect: str
) -> None:
    responses = _census_responses(defect)
    order_service = "OrderService"
    with ExitStack() as stack:
        origins = {order_service: local_origin_tls}
        for service_name in tuple(responses)[1:]:
            origins[service_name] = stack.enter_context(
                run_local_origin(ssl_context=server_ssl_context(load_gen_test_tls()))
            )
        for service_name, origin in origins.items():
            _program(origin, service=service_name, responses=responses[service_name])
        report = tmp_path / "reports"
        result = _run_probe(
            origins[order_service],
            report,
            service=order_service,
            program=CENSUS,
            arguments=(json.dumps({name: origin.base_url for name, origin in origins.items()}), defect),
        )

        observed = json.loads(result.stdout.splitlines()[-1])
        assert observed["before"] == 901
        outer = read_capture(report, "tls-probe", writer_id="probe", writer="support")
        assert len(outer) >= 2  # Genuine SDK precondition and independent cleanup.
        _assert_private(result, report)
        if defect != "none":
            assert observed["failure"] == "ValueError"
            posts = sum(request.method == "POST" for origin in origins.values() for request in origin.requests)
            if defect in {"invalid_id", "empty_prefix", "bad_prefix", "invalid_page_size"}:
                assert posts == 2  # Reject bad scope/IDs before the reader reaches the SDK.
                with pytest.raises(CaptureError):
                    read_capture(report / "owned", "owned-census", writer_id="census", writer="support")
            else:
                captured = read_capture(report / "owned", "owned-census", writer_id="census", writer="support")
                assert len(captured) == posts - 2
            assert len(outer) == 2
            return
        assert observed["failure"] is None
        assert observed["objects"] == {
            "order": [2, 1, 3],
            "line-item": [11, 12, 13],
            "association": [[11, 21]],
            "creative": [24, 21, 23, 22],
        }
        assert observed["detail"]["aspect"] is False
        assert observed["detail"]["subtype"] == "ImageRedirectCreative"
        # The SDK loses an empty scalar; the accompanying raw page retains it.
        assert observed["detail"]["notes"] is None
        assert observed["detail"]["pages"] == 7
        assert observed["detail"]["native_pages"] == 7
        assert "OFFSET 1" in observed["detail"]["queries"][1]
        assert observed["after"] == 904
        assert len(outer) == 2
        native = read_capture(report / "owned", "owned-census", writer_id="census", writer="support")
        assert len(native) == 7
        line_page = next(operation for operation in native if operation.service == "LineItemService")
        decoded = decode_body(line_page.service, line_page.operation, line_page.response_body, response=True)
        assert decoded.value.rval.results[0].notes == ""
        assert sum(request.method == "POST" for origin in origins.values() for request in origin.requests) == 9
