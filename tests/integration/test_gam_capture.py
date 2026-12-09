"""Internal SDK/TLS capture, artifact and codec contracts, unreachable through buyer BDD.

These use the existing owned-origin/capture harness, not seller behavior patches.
Scripted SOAP replies grade instrumentation and replay, not GAM business laws.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from threading import Barrier
from time import time_ns

import pytest
from lxml import etree
from zeep.xsd.valueobjects import CompoundValue

from tests.helpers.gam_capture import CapturedOperation, CaptureError, capture_scope, read_capture
from tests.helpers.gam_replay import replay_trace
from tests.helpers.gam_wsdl import (
    SOAP_NS,
    _service_schema,
    decode_body,
    render_body,
    request_arguments,
    selected_version,
)
from tests.helpers.local_http_origin import LocalOrigin, OriginResponse, hangs_up, run_local_origin
from tests.helpers.tls_material import load_gen_test_tls, server_ssl_context
from tests.integration._gam_capture_helpers import (
    CLIENT,
    HTTP_SECRET,
    SOAP_SECRET,
    _assert_private,
    _codec_exchange,
    _codec_sequence,
    _native_reasonless_fault,
    _program,
    _records,
    _reply,
    _run_probe,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]
ZERO_LIMIT = "import resource, signal\nsignal.signal(signal.SIGXFSZ, signal.SIG_IGN)\nresource.setrlimit(resource.RLIMIT_FSIZE,(0,0))\n"

PREFIX_FAILURE = (
    CLIENT
    + """
import resource, signal, os
from pathlib import Path
first = int(service.getCurrentNetwork()['id'])
size = max(path.stat().st_size for path in (Path(os.environ['SUITE_REPORT_DIR'])/'gam-capture').glob('*.jsonl'))
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE,(size,size))
second = int(service.getCurrentNetwork()['id'])
print(json.dumps({'actual_after_write_failure':[first,second]}))
"""
)


def test_probe_timeout_retains_only_metadata_after_real_sdk_progress(local_origin_tls, tmp_path: Path) -> None:
    """An actual killed native child cannot expose its command or partial output."""
    _program(local_origin_tls, responses=[(200, _reply(8123))])
    report = tmp_path / "reports"
    program = (
        CLIENT
        + f"""
import time
assert int(service.getCurrentNetwork()['id']) == 8123
print({HTTP_SECRET!r}, flush=True)
print({SOAP_SECRET!r}, file=sys.stderr, flush=True)
time.sleep(121)
"""
    )
    with pytest.raises(AssertionError, match="Native GAM probe exceeded 120s:") as failure:
        _run_probe(local_origin_tls, report, program=program)
    message = str(failure.value)
    assert HTTP_SECRET not in message and SOAP_SECRET not in message
    assert failure.value.__suppress_context__ is True
    progress = json.loads(message.split(": ", 1)[1])
    assert progress["origin_methods"] == {"GET": 1, "POST": 1}
    assert progress["capture_events"] == {"installed": 1, "request": 1, "http": 1, "response": 1}
    assert progress["seal_files"] == 0
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 1


def test_nested_approval_observer_reports_only_its_own_sdk_send(local_origin_tls, tmp_path: Path) -> None:
    report = tmp_path / "seller"
    approval = tmp_path / "approval"
    _program(local_origin_tls, responses=[(200, _reply(identifier)) for identifier in (101, 102, 103, 104)])
    program = (
        CLIENT
        + """
import logging
from pathlib import Path
from tests.helpers.gam_capture import observe_sdk, fixture_read
seller, approval = map(Path, sys.argv[3:5])
transport = logging.getLogger("zeep.transports")
transport.setLevel(logging.WARNING)
children = []
with observe_sdk(seller, 'scenario', writer_id='seller', child_observed=children.append):
    assert service.getCurrentNetwork()['id'] == 101
    with fixture_read():
        assert service.getCurrentNetwork()['id'] == 102
    with observe_sdk(approval, 'review', writer_id='approval'):
        assert service.getCurrentNetwork()['id'] == 103
    assert transport.level == logging.DEBUG
    assert service.getCurrentNetwork()['id'] == 104
assert transport.level == logging.WARNING
assert [[op.writer_id for op in child] for child in children] == [['approval']]
"""
    )
    _run_probe(local_origin_tls, report, program=program, hook=False, arguments=[str(report), str(approval)])
    outer = read_capture(report, "scenario", writer_id="seller", writer="support")
    (nested,) = read_capture(approval, "review", writer_id="approval", writer="support")
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 4
    first, last = outer
    assert first.boot == last.boot != nested.boot
    assert [etree.fromstring(op.response_body.encode()).findtext(".//{*}id") for op in (first, nested, last)] == [
        "101",
        "103",
        "104",
    ]


@pytest.mark.parametrize("production", [False, True], ids=["text-bootstrap", "json-bootstrap"])
def test_native_transport_capture_survives_bootstrap_without_capturing_render_only(
    local_origin_tls, tmp_path: Path, production: bool
) -> None:
    _program(local_origin_tls)
    before = time_ns()
    result = _run_probe(local_origin_tls, tmp_path / "reports", production=production)
    after = time_ns()
    assert '"actual_sdk_results": [8123, 8456]' in result.stdout
    assert f'"structured_logging": {str(production).lower()}' in result.stdout
    posts = [request for request in local_origin_tls.requests if request.method == "POST"]
    assert len(posts) == 2, "render-only operation reached the network"
    assert all(HTTP_SECRET in request.headers["Authorization"] for request in posts)
    assert all(SOAP_SECRET in request.body.decode() for request in posts)
    journals = list((tmp_path / "reports/gam-capture").glob("*.jsonl"))
    assert journals, "native SDK calls completed but capture left no body journal"
    records = [json.loads(line) for path in journals for line in path.read_text().splitlines()]
    requests = [record for record in records if record["event"] == "request"]
    responses = [record for record in records if record["event"] == "response"]
    assert [(record["sequence"], record["operation"], record["scope"]) for record in requests] == [
        (1, "getCurrentNetwork", "tls-probe"),
        (2, "getCurrentNetwork", "tls-probe"),
    ]
    assert [record["sequence"] for record in responses] == [1, 2]
    assert all(record["fault"] is False and record["http_attempts"] == 1 for record in responses)
    operations = read_capture(tmp_path / "reports", "tls-probe", writer_id="probe", writer="support")
    assert len(operations) == 2
    previous = before
    for operation in operations:
        assert operation.request_epoch_ns is not None and operation.response_epoch_ns is not None
        assert previous <= operation.request_epoch_ns <= operation.response_epoch_ns <= after
        previous = operation.response_epoch_ns
    assert all(etree.fromstring(record["body"].encode()).tag == f"{{{SOAP_NS}}}Body" for record in requests + responses)
    for record, request in zip(requests, posts, strict=True):
        actual = etree.fromstring(request.body).find(f"{{{SOAP_NS}}}Body")
        assert etree.tostring(etree.fromstring(record["body"].encode()), method="c14n") == etree.tostring(
            actual, method="c14n"
        )
    for record, identifier in zip(responses, (8123, 8456), strict=True):
        expected = etree.fromstring(_reply(identifier)).find(f"{{{SOAP_NS}}}Body")
        body = etree.fromstring(record["body"].encode())
        assert etree.tostring(body, method="c14n") == etree.tostring(expected, method="c14n")
        assert body.find(".//{*}id").text == str(identifier)
    _assert_private(result, tmp_path / "reports")


def test_native_reasonless_fault_is_retained_and_its_header_warning_is_sanitized(
    local_origin_tls, tmp_path: Path
) -> None:
    _native_reasonless_fault(local_origin_tls, tmp_path)


@pytest.mark.parametrize("mode", ["malformed-response", "lost-response", "redirect", "journal-io"])
def test_native_capture_failure_controls_cannot_be_read_as_complete(
    local_origin_tls, tmp_path: Path, mode: str
) -> None:
    report = tmp_path / "reports"
    program = (
        CLIENT
        + """
try:
    service.getCurrentNetwork()
except Exception as failure:
    print('actual-client-failure', type(failure).__name__)
else:
    print('actual-client-success')
"""
    )
    responses: list[tuple[int, bytes] | OriginResponse]
    if mode == "malformed-response":
        responses = [(200, f"<broken><header>{SOAP_SECRET}</header>".encode())]
    elif mode == "lost-response":
        responses = [hangs_up()]
    elif mode == "redirect":
        address = f"{local_origin_tls.base_url}/apis/ads/publisher/{selected_version()}/NetworkService"
        responses = [OriginResponse(mode="redirect", status=307, location=address), (200, _reply(8123))]
    else:
        responses = [(200, _reply(8123))]
        program = ZERO_LIMIT + program
    _program(local_origin_tls, responses=responses)
    result = _run_probe(local_origin_tls, report, program=program)
    expected_posts = 2 if mode == "redirect" else 1
    assert len([r for r in local_origin_tls.requests if r.method == "POST"]) == expected_posts
    with pytest.raises(CaptureError):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")
    if mode in ("redirect", "journal-io"):
        assert "actual-client-success" in result.stdout, "observer changed the successful vendor result"
    else:
        assert "actual-client-failure" in result.stdout
    if mode == "redirect":
        assert [r["http_attempts"] for r in _records(report) if r["event"] == "response"] == [2]
    if mode == "journal-io":
        assert "GAM_CAPTURE_FAILED" in result.stderr
    _assert_private(result, report)


def test_real_sdk_tls_refusal_has_no_origin_hit_or_false_send_witness(local_origin_tls, tmp_path: Path) -> None:
    _program(local_origin_tls)
    wrong_ca = tmp_path / "wrong-ca.pem"
    wrong_ca.write_text("")
    report = tmp_path / "reports"
    with pytest.raises(subprocess.CalledProcessError) as caught:
        _run_probe(local_origin_tls, report, ca_bundle=wrong_ca)
    assert "CERTIFICATE_VERIFY_FAILED" in caught.value.stderr or "NO_CERTIFICATE_OR_CRL_FOUND" in caught.value.stderr
    assert local_origin_tls.hits == 0
    with pytest.raises(CaptureError, match="no completed"):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")


def test_runner_given_and_cleanup_native_calls_are_not_writer_calls(local_origin_tls, tmp_path: Path) -> None:
    report = tmp_path / "reports"
    for hook in (False, True, False):
        _program(local_origin_tls)
        _run_probe(local_origin_tls, report, hook=hook)
    assert len([r for r in local_origin_tls.requests if r.method == "POST"]) == 6
    operations = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert len(operations) == 2 and len({operation.boot for operation in operations}) == 1
    assert all(operation.writer == "support" for operation in operations), "probe was mislabeled as app writer"
    with pytest.raises(CaptureError, match="no completed"):
        read_capture(report, "tls-probe", writer_id="probe")


def test_capture_scope_refuses_overlap_and_preserves_foreign_control(tmp_path: Path) -> None:
    with capture_scope(tmp_path, "outer", writer_id="probe", argv0="-c"):
        with pytest.raises(CaptureError, match="another capture"):
            with capture_scope(tmp_path, "inner", writer_id="probe", argv0="-c"):
                raise AssertionError("overlapping scope was accepted")
        (active,) = (tmp_path / "gam-capture").glob("active-*.json")
        assert json.loads(active.read_text())["scope"] == "outer"
    assert not active.exists()


def test_distinct_writers_can_capture_overlapping_scenarios(local_origin_tls, tmp_path: Path) -> None:
    report = tmp_path / "shared"
    with (
        capture_scope(report, "booking-one", writer_id="first", argv0="-c"),
        capture_scope(report, "booking-two", writer_id="second", argv0="-c"),
    ):
        for writer, identifier in (("first", 8123), ("second", 9432)):
            _program(local_origin_tls, responses=[(200, _reply(identifier))] * 2)
            result = _run_probe(local_origin_tls, report, writer_id=writer, manage_scope=False)
            assert f'"actual_sdk_results": [{identifier}, {identifier}]' in result.stdout
    for scope, writer, identifier in (("booking-one", "first", "8123"), ("booking-two", "second", "9432")):
        operations = read_capture(report, scope, writer_id=writer, writer="support")
        assert len(operations) == 2
        for operation in operations:
            assert operation.writer_id == writer and operation.scope == scope
            assert etree.fromstring(operation.response_body.encode()).findtext(".//{*}id") == identifier


def test_an_idle_observer_can_attest_a_window_without_an_http_post(local_origin_tls, tmp_path: Path) -> None:
    report = tmp_path / "reports"
    scope = "idle-buyer-action"
    with capture_scope(report, scope, writer_id="probe", argv0="-c", allow_empty=True):
        _run_probe(local_origin_tls, report, program="pass", manage_scope=False)
    assert not local_origin_tls.requests
    assert read_capture(report, scope, writer_id="probe", writer="support") == []
    with pytest.raises(CaptureError, match="no completed"):
        read_capture(report, scope, writer_id="absent", writer="support")


def test_wrong_server_alone_cannot_satisfy_silent_intended_writer(local_origin_tls, tmp_path: Path) -> None:
    _program(local_origin_tls)
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, writer_id="wrong-server")
    assert '"actual_sdk_results": [8123, 8456]' in result.stdout
    assert len([r for r in local_origin_tls.requests if r.method == "POST"]) == 2
    with pytest.raises(CaptureError, match="no completed"):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")
    _assert_private(result, report)


@pytest.mark.parametrize("attempts", [0, 2])
def test_reader_rejects_bad_http_receipts_even_without_a_later_failure_marker(
    local_origin_tls, tmp_path: Path, attempts: int
) -> None:
    _program(local_origin_tls)
    report = tmp_path / "reports"
    _run_probe(local_origin_tls, report)
    (journal,) = list((report / "gam-capture").glob("*.jsonl"))
    records = _records(report)
    # Counterfactual over real SDK records: loss before a later failure marker
    # cannot turn an already-visible invalid pair into a complete observation.
    for row in records:
        if row["event"] == "response":
            row["http_attempts"] = attempts
    journal.write_text("".join(json.dumps(row) + "\n" for row in records))
    # Deliberately lying, test-local seal: isolate the independent reader check.
    # Real writer seals and actual run/source identity are never rewritten.
    (seal_path,) = list((report / "gam-capture/seals").glob("*.json"))
    seal = json.loads(seal_path.read_text())
    seal.update(prefix_size=journal.stat().st_size, prefix_sha256=hashlib.sha256(journal.read_bytes()).hexdigest())
    seal_path.write_text(json.dumps(seal))
    with pytest.raises(CaptureError, match="HTTP receipt"):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")


def test_native_http500_with_success_body_is_not_a_successful_pair(local_origin_tls, tmp_path: Path) -> None:
    _program(local_origin_tls, responses=[(500, _reply(8123))])
    program = (
        CLIENT
        + """
try:
    service.getCurrentNetwork()
except Exception as failure:
    print('native-http500-failed', type(failure).__name__)
else:
    raise AssertionError('native HTTP failure became success')
"""
    )
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, program=program)
    assert "native-http500-failed" in result.stdout
    with pytest.raises(CaptureError):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")
    _assert_private(result, report)


def test_native_batch_request_order_and_response_body_are_retained(local_origin_tls, tmp_path: Path) -> None:
    values = [{"id": 8002, "name": "second", "advertiserId": 123}, {"id": 8001, "name": "first", "advertiserId": 123}]
    reply = _reply(0, service="OrderService", operation="createOrders", value=values)
    _program(local_origin_tls, service="OrderService", responses=[(200, reply)])
    program = (
        CLIENT
        + """
result = service.createOrders([{'name':'first','advertiserId':123,'traffickerId':456},
                               {'name':'second','advertiserId':123,'traffickerId':456}])
assert [item['name'] for item in result] == ['second','first']
print('native-two-object-batch')
"""
    )
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, service="OrderService", program=program)
    assert "native-two-object-batch" in result.stdout
    (observed,) = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    (post,) = [request for request in local_origin_tls.requests if request.method == "POST"]
    actual = etree.fromstring(post.body).find(f"{{{SOAP_NS}}}Body")
    request = etree.fromstring(observed.request_body.encode())
    response = etree.fromstring(observed.response_body.encode())
    assert etree.tostring(request, method="c14n") == etree.tostring(actual, method="c14n")
    assert [node.text for node in request.findall(".//{*}name")] == ["first", "second"]
    assert [node.text for node in response.findall(".//{*}name")] == ["second", "first"]
    expected = etree.fromstring(reply).find(f"{{{SOAP_NS}}}Body")
    assert etree.tostring(response, method="c14n") == etree.tostring(expected, method="c14n")
    _assert_private(result, report)


def _native_threaded_capture(local_origin_tls, tmp_path: Path) -> list[CapturedOperation]:
    _program(local_origin_tls, responses=[(200, _reply(8123))])
    received = Barrier(2, timeout=30)

    def rendezvous(origin: LocalOrigin) -> Callable[[], None]:
        def wait() -> None:
            if origin.requests[-1].method == "POST":
                received.wait()

        return wait

    with run_local_origin(ssl_context=server_ssl_context(load_gen_test_tls())) as other:
        _program(other, responses=[(200, _reply(8456))])
        local_origin_tls.on_request = rendezvous(local_origin_tls)
        other.on_request = rendezvous(other)
        program = (
            CLIENT
            + """
from concurrent.futures import ThreadPoolExecutor
from threading import get_ident, Barrier
other = client.GetService('NetworkService', server=sys.argv[3])
barrier = Barrier(2)
def call(peer):
    barrier.wait()
    return {'thread':get_ident(), 'id':int(peer.getCurrentNetwork()['id'])}
with ThreadPoolExecutor(max_workers=2) as pool:
    returned = list(pool.map(call, [service, other]))
print(json.dumps({'thread_results':returned}))
"""
        )
        report = tmp_path / "reports"
        result = _run_probe(local_origin_tls, report, program=program, arguments=[other.base_url])
    actual = json.loads(next(line for line in result.stdout.splitlines() if '"thread_results"' in line))[
        "thread_results"
    ]
    operations = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert len(operations) == 2 and len({operation.thread for operation in operations}) == 2
    by_thread = {row["thread"]: row["id"] for row in actual}
    assert {
        operation.thread: int(etree.fromstring(operation.response_body.encode()).find(".//{*}id").text)
        for operation in operations
    } == by_thread
    _assert_private(result, report)
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 1
    assert len([request for request in other.requests if request.method == "POST"]) == 1
    return operations


def test_native_threads_pair_by_identity(local_origin_tls, tmp_path: Path) -> None:
    _native_threaded_capture(local_origin_tls, tmp_path)


def test_complete_prefix_cannot_hide_a_later_real_journal_write_failure(local_origin_tls, tmp_path: Path) -> None:
    _program(local_origin_tls)
    program = PREFIX_FAILURE
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, program=program)
    assert '"actual_after_write_failure": [8123, 8456]' in result.stdout
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 2
    assert "GAM_CAPTURE_FAILED" in result.stderr
    assert len([record for record in _records(report) if record["event"] == "response"]) == 1
    with pytest.raises(CaptureError):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")
    _assert_private(result, report)


def _native_distinct_scopes(local_origin_tls, tmp_path: Path) -> tuple[CapturedOperation, CapturedOperation]:
    _program(local_origin_tls)
    program = (
        CLIENT
        + """
import os
from pathlib import Path
from tests.helpers.gam_capture import capture_scope, read_capture, CaptureError
report = Path(os.environ['SUITE_REPORT_DIR'])
for scope, expected in [('first',8123),('second',8456)]:
    with capture_scope(report,scope,writer_id='probe',argv0='-c'):
        assert int(service.getCurrentNetwork()['id']) == expected
    assert len(read_capture(report,scope,writer_id='probe',writer='support')) == 1
assert len(read_capture(report,'first',writer_id='probe',writer='support')) == 1
try:
    with capture_scope(report,'first',writer_id='probe',argv0='-c'):
        raise AssertionError('old seal covered a reused scope')
except CaptureError:
    print('explicit-close-and-reuse-guard')
"""
    )
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, program=program, manage_scope=False)
    assert "explicit-close-and-reuse-guard" in result.stdout
    (first,) = read_capture(report, "first", writer_id="probe", writer="support")
    (second,) = read_capture(report, "second", writer_id="probe", writer="support")
    assert first.boot == second.boot and first.generation != second.generation
    assert (first.sequence, second.sequence) == (1, 2)
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 2
    _assert_private(result, report)

    return first, second


def test_explicit_close_seals_each_scope_without_invalidating_an_earlier_prefix(
    local_origin_tls, tmp_path: Path
) -> None:
    _native_distinct_scopes(local_origin_tls, tmp_path)


@pytest.mark.parametrize("corruption", ["missing-seal", "old-generation", "wrong-count", "changed-prefix"])
def test_reader_requires_matching_positive_completion(local_origin_tls, tmp_path: Path, corruption: str) -> None:
    _program(local_origin_tls)
    report = tmp_path / "reports"
    _run_probe(local_origin_tls, report)
    (seal_path,) = list((report / "gam-capture/seals").glob("*.json"))
    seal = json.loads(seal_path.read_text())
    if corruption == "missing-seal":
        seal_path.unlink()
    elif corruption == "changed-prefix":
        (journal,) = list((report / "gam-capture").glob("*.jsonl"))
        journal.write_bytes(journal.read_bytes().replace(b"getCurrentNetwork", b"getUnownedNetwork"))
    else:
        seal["generation" if corruption == "old-generation" else "completed"] = (
            "old" if corruption == "old-generation" else 1
        )
        seal_path.write_text(json.dumps(seal))
    with pytest.raises(CaptureError):
        read_capture(report, "tls-probe", writer_id="probe", writer="support")


@pytest.mark.parametrize("first_failure", ["after-prefix", "before-scope-row"])
def test_reader_rejects_restarted_writer_even_if_only_healthy_replacement_seals(
    local_origin_tls, tmp_path: Path, first_failure: str
) -> None:
    report = tmp_path / "reports"
    first_program = (
        PREFIX_FAILURE
        if first_failure == "after-prefix"
        else ZERO_LIMIT + CLIENT + "print(int(service.getCurrentNetwork()['id']))"
    )
    with capture_scope(report, "restart", writer_id="probe", argv0="-c"):
        _program(local_origin_tls)
        failed_writer = _run_probe(local_origin_tls, report, program=first_program, manage_scope=False)
        assert "GAM_CAPTURE_FAILED" in failed_writer.stderr
        first_records = _records(report)
        assert len([row for row in first_records if row["event"] == "response"]) == (
            1 if first_failure == "after-prefix" else 0
        )
        if first_failure == "before-scope-row":
            assert all(row["event"] == "installed" and row.get("generation") is None for row in first_records)
            assert "8123" in failed_writer.stdout
        else:
            assert '"actual_after_write_failure": [8123, 8456]' in failed_writer.stdout
        _program(local_origin_tls)
        healthy_writer = _run_probe(local_origin_tls, report, manage_scope=False)
        assert '"actual_sdk_results": [8123, 8456]' in healthy_writer.stdout
    assert len(list((report / "gam-capture/seals").glob("*.json"))) == 1
    assert len([row for row in _records(report) if row["event"] == "installed"]) == 2
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == (
        4 if first_failure == "after-prefix" else 3
    )
    with pytest.raises(CaptureError):
        read_capture(report, "restart", writer_id="probe", writer="support")
    # Native support startup is not eligibility for an actual application window.
    with pytest.raises(CaptureError):
        with capture_scope(report, "actual-app", writer_id="probe"):
            raise AssertionError("support probe satisfied application eligibility")
    _assert_private(failed_writer, report)
    _assert_private(healthy_writer, report)


@pytest.mark.parametrize("statement_query", ["WHERE id = 8123", ""], ids=["nonempty-query", "empty-query"])
def test_native_empty_polymorphic_action_survives_typed_body_roundtrip(
    local_origin_tls, tmp_path: Path, statement_query: str
) -> None:
    """Preserve the working empty subtype and every present statement field."""
    _program(
        local_origin_tls,
        service="OrderService",
        responses=[(200, _reply(0, service="OrderService", operation="performOrderAction", value={"numChanges": 1}))],
    )
    program = (
        CLIENT
        + """
result = service.performOrderAction({'xsi_type':'ApproveOrders'}, {'query':sys.argv[3]})
assert int(result['numChanges']) == 1
print('native-empty-action-completed')
"""
    )
    report = tmp_path / "reports"
    result = _run_probe(local_origin_tls, report, service="OrderService", program=program, arguments=[statement_query])
    assert "native-empty-action-completed" in result.stdout
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 1
    (observed,) = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    original = etree.fromstring(observed.request_body.encode())
    action = original.find(".//{*}orderAction")
    assert action is not None and len(action) == 0
    xsi_type = "{http://www.w3.org/2001/XMLSchema-instance}type"
    assert action.get(xsi_type).split(":")[-1] == "ApproveOrders"
    _assert_private(result, report)

    query = original.find(".//{*}query")
    assert query is not None and (query.text or "") == statement_query

    # Experiment 208 proved the subtype itself works; 826 proved an empty
    # query disappears in Zeep's typed-only parse/render. Grade the local codec.
    decoded = decode_body("OrderService", "performOrderAction", observed.request_body)
    rendered = etree.fromstring(render_body("OrderService", "performOrderAction", decoded))
    restored = rendered.find(".//{*}orderAction")
    assert restored is not None, "typed body roundtrip erased the present empty orderAction"
    assert restored.get(xsi_type) is not None, "typed body roundtrip erased the empty action's subtype"
    assert restored.get(xsi_type).split(":")[-1] == "ApproveOrders"
    restored_query = rendered.find(".//{*}query")
    assert restored_query is not None, "typed body roundtrip erased the present query"
    assert (restored_query.text or "") == statement_query

    # The real SDK packer must preserve the same presence when replay sends it.
    proxy, schema = _service_schema("OrderService", selected_version())
    assert isinstance(decoded.value, CompoundValue)
    args = request_arguments(decoded)
    assert args == ({"xsi_type": "ApproveOrders"}, {"query": statement_query})
    packed = proxy._PackArguments("performOrderAction", args)
    envelope = proxy.zeep_client.create_message(proxy.zeep_client.service, "performOrderAction", *packed)
    packed_body = envelope.find(f"{{{SOAP_NS}}}Body")
    schema.assertValid(packed_body[0])
    packed_query = packed_body.find(".//{*}query")
    assert packed_query is not None and (packed_query.text or "") == statement_query
    packed_action = packed_body.find(".//{*}orderAction")
    assert packed_action is not None and len(packed_action) == 0
    assert packed_action.get(xsi_type).split(":")[-1] == "ApproveOrders"


@pytest.mark.parametrize("shape", ["user-falsy", "ordered-orders", "one-empty-order"])
def test_native_codec_preserves_full_response_wrapper_and_values(local_origin_tls, tmp_path: Path, shape: str) -> None:
    if shape == "user-falsy":
        service, operation, args = "UserService", "getCurrentUser", []
        reply = {"id": 0, "name": "", "isActive": False, "isServiceAccount": False}
    else:
        service, operation, args = "OrderService", "getOrdersByStatement", [{"query": ""}]
        reply = {
            "totalResultSetSize": 0,
            "startIndex": 0,
            "results": [{}]
            if shape == "one-empty-order"
            else [{"id": 8123, "name": ""}, {"id": 8456, "name": "second"}],
        }
    observed = _codec_exchange(local_origin_tls, tmp_path / "reports", service, operation, args, reply)
    decoded = decode_body(service, operation, observed.response_body, response=True)
    restored = etree.fromstring(render_body(service, operation, decoded, response=True))
    assert etree.QName(restored[0]).localname == operation + "Response"
    assert len(restored[0]) == 1 and etree.QName(restored[0][0]).localname == "rval"
    rval = restored[0][0]
    if shape == "user-falsy":
        assert [(etree.QName(node).localname, node.text or "") for node in rval] == [
            ("id", "0"),
            ("name", ""),
            ("isActive", "false"),
            ("isServiceAccount", "false"),
        ]
        assert rval.find("{*}email") is None
        assert isinstance(decoded.value, CompoundValue)
        assert decoded.value.rval.id == 0 and decoded.value.rval.isActive is False
        assert decoded.value.rval.name == ""
    else:
        assert rval.find("{*}totalResultSetSize").text == "0"
        assert rval.find("{*}startIndex").text == "0"
        results = rval.findall("{*}results")
        if shape == "one-empty-order":
            assert len(results) == 1 and len(results[0]) == 0
        else:
            assert [row.find("{*}id").text for row in results] == ["8123", "8456"]
            assert results[0].find("{*}name") is not None and results[0].find("{*}name").text is None
            assert results[1].find("{*}name").text == "second"


def test_native_codec_preserves_ordered_polymorphic_binding_values(local_origin_tls, tmp_path: Path) -> None:
    bindings = [
        {"key": "false", "value": {"xsi_type": "BooleanValue", "value": False}},
        {"key": "zero", "value": {"xsi_type": "NumberValue", "value": "0"}},
        {"key": "empty", "value": {"xsi_type": "TextValue", "value": ""}},
    ]
    observed = _codec_exchange(
        local_origin_tls,
        tmp_path / "reports",
        "OrderService",
        "performOrderAction",
        [{"xsi_type": "ApproveOrders"}, {"query": "WHERE id = :zero", "values": bindings}],
        {"numChanges": 1},
    )
    decoded = decode_body("OrderService", "performOrderAction", observed.request_body)
    restored = etree.fromstring(render_body("OrderService", "performOrderAction", decoded))
    values = restored.findall(".//{*}filterStatement/{*}values")
    assert [row.find("{*}key").text for row in values] == ["false", "zero", "empty"]
    assert [
        row.find("{*}value").get("{http://www.w3.org/2001/XMLSchema-instance}type").split(":")[-1] for row in values
    ] == ["BooleanValue", "NumberValue", "TextValue"]
    assert [(row.find("{*}value/{*}value").text or "") for row in values] == ["false", "0", ""]


@pytest.mark.parametrize("mode", ["body-text", "operation-tail", "nil", "unknown-subtype"])
def test_codec_rejects_unsupported_request_representation(local_origin_tls, tmp_path: Path, mode: str) -> None:
    observed = _codec_exchange(
        local_origin_tls,
        tmp_path / "reports",
        "OrderService",
        "performOrderAction",
        [{"xsi_type": "ApproveOrders"}, {"query": "WHERE id = 8123"}],
        {"numChanges": 1},
    )
    body = etree.fromstring(observed.request_body.encode())
    if mode == "body-text":
        body.text = "unconsumed-body-text"
    elif mode == "operation-tail":
        body[0].tail = "unconsumed-operation-tail"
    elif mode == "nil":
        query = body.find(".//{*}query")
        query.text = None
        query.set("{http://www.w3.org/2001/XMLSchema-instance}nil", "true")
    else:
        action = body.find(".//{*}orderAction")
        xsi = "{http://www.w3.org/2001/XMLSchema-instance}type"
        action.set(xsi, action.get(xsi).split(":")[0] + ":UnknownAction")
    # Counterfactual alteration of actual captured bytes, not a vendor-law claim.
    with pytest.raises((ValueError, etree.LxmlError)):
        decoded = decode_body("OrderService", "performOrderAction", etree.tostring(body))
        render_body("OrderService", "performOrderAction", decoded)


def test_codec_refuses_unapproved_boolean_lexical_normalization(local_origin_tls, tmp_path: Path) -> None:
    observed = _codec_exchange(
        local_origin_tls, tmp_path / "reports", "UserService", "getCurrentUser", [], {"isActive": False}
    )
    body = etree.fromstring(observed.response_body.encode())
    body.find(".//{*}isActive").text = "0"  # XSD-valid, but rendering canonicalizes to false.
    decoded = decode_body("UserService", "getCurrentUser", etree.tostring(body), response=True)
    with pytest.raises(ValueError, match="lossy"):
        render_body("UserService", "getCurrentUser", decoded, response=True)


def test_replay_uses_independent_call_result_and_public_held_state(local_origin_tls, tmp_path: Path) -> None:
    """A real captured reply of 99 cannot supply the fresh stand-in's answer of 1."""
    from tests.helpers.gam_contract import GamContract
    from tests.helpers.gam_contract import record as soap_record

    target = GamContract(live=False)
    try:
        given = target.order("replay-given")
        identifier = given["id"]
        assert isinstance(identifier, (str, int))
        where = f"id = {identifier}"
        given_events = deepcopy(target.events)
        observed = _codec_exchange(
            local_origin_tls,
            tmp_path / "reports",
            "OrderService",
            "performOrderAction",
            [{"xsi_type": "ApproveOrders"}, {"query": f"WHERE {where}"}],
            {"numChanges": 99},
        )
        request = etree.fromstring(observed.request_body.encode())
        assert request.find(".//{*}query").text == f"WHERE {where}"
        native_reply = decode_body("OrderService", "performOrderAction", observed.response_body, response=True)
        assert isinstance(native_reply.value, CompoundValue)
        assert native_reply.value.rval.numChanges == 99

        replayed = replay_trace([observed], target)

        assert replayed.event_start == len(given_events)
        assert target.events[: replayed.event_start] == given_events
        assert len(replayed.results) == 1
        assert soap_record(replayed.results[0])["numChanges"] == 1
        (actual,) = target.select("OrderService", "getOrdersByStatement", where)
        assert str(actual["id"]) == str(identifier)
        assert actual["status"] == "APPROVED"
    finally:
        target.close(tmp_path / "replay-target.json")


def test_replay_preserves_sequential_noncommutative_updates(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_contract import GamContract, rows

    target = GamContract(live=False)
    try:
        order = target.order("replay-sequence")
        line = target.line(order)
        where = f"id = {line['id']}"
        (held,) = target.select("LineItemService", "getLineItemsByStatement", where)
        first = {**held, "name": "replay-first"}
        second = {**held, "name": "replay-second"}
        given_events = deepcopy(target.events)
        report = tmp_path / "reports"
        observed = _codec_sequence(
            local_origin_tls,
            report,
            "LineItemService",
            [
                ("updateLineItems", [[first]], [{"id": line["id"], "name": "wire-first"}]),
                ("updateLineItems", [[second]], [{"id": line["id"], "name": "wire-second"}]),
            ],
        )
        records = _records(report)
        requests = [index for index, row in enumerate(records) if row["event"] == "request"]
        responses = [index for index, row in enumerate(records) if row["event"] == "response"]
        assert requests[0] < responses[0] < requests[1] < responses[1]
        assert [etree.fromstring(op.request_body.encode()).find(".//{*}name").text for op in observed] == [
            "replay-first",
            "replay-second",
        ]

        replayed = replay_trace(observed, target)

        assert replayed.event_start == len(given_events)
        assert target.events[: replayed.event_start] == given_events
        assert [rows(reply)[0]["name"] for reply in replayed.results] == ["replay-first", "replay-second"]
        (actual,) = target.select("LineItemService", "getLineItemsByStatement", where)
        assert actual["name"] == "replay-second"
        assert actual["status"] == held["status"]
    finally:
        target.close(tmp_path / "replay-sequence-target.json")


def test_replay_rejects_genuine_overlapping_intervals_before_target_calls(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_contract import GamContract

    observed = _native_threaded_capture(local_origin_tls, tmp_path)
    records = _records(tmp_path / "reports")
    requests = [index for index, row in enumerate(records) if row["event"] == "request"]
    responses = [index for index, row in enumerate(records) if row["event"] == "response"]
    assert max(requests) < min(responses), "origin rendezvous did not establish genuine overlap"
    target = GamContract(live=False)
    try:
        given = target.order("overlap-unrelated")
        given_events = deepcopy(target.events)

        with pytest.raises(ValueError, match="overlap"):
            replay_trace(observed, target)

        assert target.events == given_events
        (actual,) = target.select("OrderService", "getOrdersByStatement", f"id = {given['id']}")
        assert actual["name"] == given["name"] and actual["status"] == "DRAFT"
    finally:
        target.close(tmp_path / "replay-overlap-target.json")


def test_replay_fault_observation_does_not_supply_the_target_answer(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_contract import GamContract, rows

    observed = _native_reasonless_fault(local_origin_tls, tmp_path)
    assert observed.fault
    target = GamContract(live=False)
    try:
        target.order("fault-unrelated")
        given_events = deepcopy(target.events)

        replayed = replay_trace([observed], target)

        assert replayed.event_start == len(given_events)
        assert target.events[: replayed.event_start] == given_events
        (created,) = rows(replayed.results[0])
        assert created["name"] == "owned-name"
        (actual,) = target.select("OrderService", "getOrdersByStatement", f"id = {created['id']}")
        assert actual["name"] == "owned-name" and actual["status"] == "DRAFT"
        assert observed.fault and "UniqueError" in observed.response_body
    finally:
        target.close(tmp_path / "replay-fault-target.json")


def test_replay_preflights_unsupported_native_operation_before_valid_prefix(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_contract import GamContract

    target = GamContract(live=False)
    try:
        order = target.order("unsupported-unrelated")
        given_events = deepcopy(target.events)
        observed = _codec_sequence(
            local_origin_tls,
            tmp_path / "reports",
            "OrderService",
            [
                (
                    "performOrderAction",
                    [{"xsi_type": "ApproveOrders"}, {"query": f"WHERE id = {order['id']}"}],
                    {"numChanges": 99},
                ),
                ("updateOrders", [[{**order, "name": "unsupported-replacement"}]], [order]),
            ],
        )
        assert [operation.operation for operation in observed] == ["performOrderAction", "updateOrders"]

        with pytest.raises(ValueError, match="unsupported"):
            replay_trace(observed, target)

        assert target.events == given_events, "unsupported suffix allowed the valid prefix to mutate the target"
        (actual,) = target.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
        assert actual["name"] == order["name"] and actual["status"] == "DRAFT"
    finally:
        target.close(tmp_path / "replay-unsupported-target.json")


def test_replay_rejects_two_genuine_generations_before_target_calls(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_contract import GamContract

    first, second = _native_distinct_scopes(local_origin_tls, tmp_path)
    target = GamContract(live=False)
    try:
        given = target.order("generation-unrelated")
        given_events = deepcopy(target.events)

        with pytest.raises(ValueError, match="scope|generation"):
            replay_trace([first, second], target)

        assert target.events == given_events
        (actual,) = target.select("OrderService", "getOrdersByStatement", f"id = {given['id']}")
        assert actual["name"] == given["name"] and actual["status"] == "DRAFT"
    finally:
        target.close(tmp_path / "replay-generation-target.json")


def test_replay_retains_independent_target_fault_and_continues_to_later_read(local_origin_tls, tmp_path: Path) -> None:
    from googleads.errors import GoogleAdsServerFault

    from tests.helpers.gam_contract import GamContract, fault_errors, record, rows

    target = GamContract(live=False)
    try:
        given = target.order("duplicate-refusal")
        where = f"id = {given['id']}"
        given_events = deepcopy(target.events)
        observed = _codec_sequence(
            local_origin_tls,
            tmp_path / "reports",
            "OrderService",
            [
                (
                    "createOrders",
                    [
                        [
                            {
                                "name": given["name"],
                                "advertiserId": target.advertiser_id,
                                "traffickerId": target.trafficker_id,
                            }
                        ]
                    ],
                    [{"id": 8675309, "name": given["name"]}],
                ),
                (
                    "getOrdersByStatement",
                    [{"query": f"WHERE {where}"}],
                    {"totalResultSetSize": 0, "startIndex": 0, "results": []},
                ),
            ],
        )
        assert len(observed) == 2 and not any(operation.fault for operation in observed)
        native_created = decode_body("OrderService", "createOrders", observed[0].response_body, response=True)
        native_page = decode_body("OrderService", "getOrdersByStatement", observed[1].response_body, response=True)
        assert isinstance(native_created.value, CompoundValue) and native_created.value.rval[0].id == 8675309
        assert isinstance(native_page.value, CompoundValue) and native_page.value.rval.totalResultSetSize == 0

        replayed = replay_trace(observed, target)

        assert replayed.event_start == len(given_events)
        assert target.events[: replayed.event_start] == given_events
        assert len(replayed.results) == 2
        actual_fault = replayed.results[0]
        assert isinstance(actual_fault, GoogleAdsServerFault)
        assert [error["type"] for error in fault_errors(actual_fault)] == ["UniqueError"]
        assert "reason" not in actual_fault.errors[0].__values__
        actual_page = record(replayed.results[1])
        assert actual_page["totalResultSetSize"] == 1
        assert [(row["id"], row["name"]) for row in rows(actual_page["results"])] == [(given["id"], given["name"])]
        assert [(event["phase"], event["operation"]) for event in target.events[replayed.event_start :]] == [
            ("send", "createOrders"),
            ("fault", "createOrders"),
            ("send", "getOrdersByStatement"),
            ("reply", "getOrdersByStatement"),
        ]
        (actual,) = target.select("OrderService", "getOrdersByStatement", where)
        assert actual["id"] == given["id"] and actual["name"] == given["name"]
        assert actual["status"] == "DRAFT"
    finally:
        target.close(tmp_path / "replay-independent-fault-target.json")
