"""Native SDK/TLS request dependence below buyer BDD, not a GAM business-law probe."""

from __future__ import annotations

import json
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path

import pytest
from lxml import etree

from scripts.audit.compare_payloads import ValueDifference, ValuePath, value_differences
from tests.helpers.gam_capture import read_capture
from tests.helpers.gam_contract import GamContract, mutable_soap_value, record, rows
from tests.helpers.gam_replay import (
    CorrespondenceError,
    EntityKind,
    EntityRef,
    IdentityFact,
    ReplayIdentities,
    configured_reference_facts,
    reference_paths,
    replay_trace,
    rewrite_references,
)
from tests.helpers.gam_wsdl import decode_body, render_outcome, request_arguments, wire_value
from tests.integration._gam_capture_helpers import (
    CLIENT,
    _assert_private,
    _codec_exchange,
    _envelope,
    _program,
    _reply,
    _run_probe,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


def _program_sequence(origin, replies: Sequence[tuple[str, bytes]]) -> None:
    """One shared HTTP schedule for real SDK calls across cached service proxies."""
    programmed = {}
    for service in dict.fromkeys(service for service, _ in replies):
        _program(origin, service=service, responses=[(200, body) for name, body in replies if name == service])
        programmed[service] = list(origin.sequence)
    positions = dict.fromkeys(programmed, 1)
    sequence = []
    seen = set()
    for service, _ in replies:
        if service not in seen:
            sequence.append(programmed[service][0])
            seen.add(service)
        sequence.append(programmed[service][positions[service]])
        positions[service] += 1
    origin.respond_in_sequence(sequence, content_type="text/xml")


def test_fixture_and_approval_writers_share_the_created_order_by_identity(local_origin_tls, tmp_path: Path) -> None:
    from tests.helpers.gam_replay import prepare_history, replay_prepared

    target = GamContract(live=False)
    order = {"name": f"{target.prefix} cross-writer", "advertiserId": 700, "traffickerId": 41}
    statement = {
        "query": "WHERE id = :orderId",
        "values": [{"key": "orderId", "value": {"xsi_type": "NumberValue", "value": "8123"}}],
    }
    try:
        fixture = _codec_exchange(
            local_origin_tls, tmp_path / "fixture", "OrderService", "createOrders", [[order]], [{**order, "id": 8123}]
        )
        local_origin_tls.reset()
        approval = _codec_exchange(
            local_origin_tls,
            tmp_path / "approval",
            "OrderService",
            "performOrderAction",
            [{"xsi_type": "ApproveOrders"}, statement],
            {"numChanges": 1},
        )
        assert fixture.boot != approval.boot and fixture.process != approval.process
        user = {"role": "current-user"}
        identity = ReplayIdentities(
            (*configured_reference_facts(700, "001"), IdentityFact(EntityRef(EntityKind.USER, 41), user)),
            (
                *configured_reference_facts(int(target.advertiser_id), target.ad_unit_id),
                IdentityFact(EntityRef(EntityKind.USER, int(target.trafficker_id)), user),
            ),
        )
        history = prepare_history([[approval], [fixture]])
        assert [op.operation for op, _ in history] == ["createOrders", "performOrderAction"]
        result = replay_prepared(history, target, identities=identity)
        (created,) = rows(result.results[0])
        assert created["id"] != 8123 and record(result.results[1])["numChanges"] == 1
        (held,) = target.select("OrderService", "getOrdersByStatement", f"id = {created['id']}")
        assert held["name"] == order["name"] and held["status"] == "APPROVED"
    finally:
        target.close(tmp_path / "cross-writer-target.json")


@pytest.fixture
def approved_native_trace(local_origin_tls, tmp_path: Path):
    target = GamContract(live=False)
    line = target.line_payload(
        {"id": 8123},
        "identity-line",
        targeting={"inventoryTargeting": {"targetedAdUnits": [{"adUnitId": "001"}]}},
    )
    order = {"name": f"{target.prefix} identity-order", "advertiserId": 700, "traffickerId": 41}
    _program_sequence(
        local_origin_tls,
        [
            (service, _reply(0, service=service, operation=operation, value=value))
            for service, operation, value in [
                ("UserService", "getCurrentUser", {"id": 41, "name": "native-user"}),
                ("NetworkService", "getCurrentNetwork", {"id": 9, "timeZone": "UTC", "currencyCode": "USD"}),
                ("OrderService", "createOrders", [{"id": 8123, **order}]),
                ("LineItemService", "createLineItems", [{"id": 8456, **line}]),
                ("OrderService", "performOrderAction", {"numChanges": 99}),
            ]
        ],
    )
    report = tmp_path / "native"
    program = (
        CLIENT
        + """
user = service.getCurrentUser()
client.GetService('NetworkService', server=sys.argv[1]).getCurrentNetwork()
orders = client.GetService('OrderService', server=sys.argv[1])
order_payload, line_payload = json.loads(sys.argv[3])
order_payload['traffickerId'] = int(user['id'])
order = orders.createOrders([order_payload])[0]
lines = client.GetService('LineItemService', server=sys.argv[1])
line_payload['orderId'] = int(order['id'])
lines.createLineItems([line_payload])
statement = ad_manager.StatementBuilder().Where('id = :orderId').WithBindVariable('orderId', int(order['id'])).ToStatement()
assert orders.performOrderAction({'xsi_type':'ApproveAndOverbookOrders'}, statement)['numChanges'] == 99
print('native-approved-sequence')
"""
    )
    result = _run_probe(
        local_origin_tls,
        report,
        service="UserService",
        program=program,
        arguments=[json.dumps([order, line])],
    )
    assert "native-approved-sequence" in result.stdout
    _assert_private(result, report)
    operations = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert [(operation.service, operation.operation) for operation in operations] == [
        ("UserService", "getCurrentUser"),
        ("NetworkService", "getCurrentNetwork"),
        ("OrderService", "createOrders"),
        ("LineItemService", "createLineItems"),
        ("OrderService", "performOrderAction"),
    ]
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 5
    approval = etree.fromstring(operations[-1].request_body.encode())
    assert approval.find(".//{*}query").text.startswith("WHERE id = :orderId")
    assert approval.find(".//{*}values/{*}value/{*}value").text == "8123"
    line_body = etree.fromstring(operations[3].request_body.encode())
    assert line_body.find(".//{*}orderId").text == "8123"
    assert line_body.find(".//{*}adUnitId").text == "001"
    try:
        yield target, operations
    finally:
        target.close(tmp_path / "actual-target.json")


def test_approved_order_uses_independent_created_ids_in_later_requests(approved_native_trace) -> None:
    target, operations = approved_native_trace
    initial = ReplayIdentities(
        configured_reference_facts(700, "001"),
        configured_reference_facts(int(target.advertiser_id), target.ad_unit_id),
    )
    original_bodies = [operation.request_body for operation in operations]
    given_events = deepcopy(target.events)

    replayed = replay_trace(operations, target, identities=initial)

    assert target.events[: replayed.event_start] == given_events
    (created_order,) = rows(replayed.results[2])
    (created_line,) = rows(replayed.results[3])
    assert created_order["id"] != 8123 and created_line["id"] != 8456
    assert record(replayed.results[-1])["numChanges"] == 1
    original_reply = decode_body("OrderService", "performOrderAction", operations[-1].response_body, response=True)
    assert original_reply.value.rval.numChanges == 99
    assert replayed.correspondence is not None
    network = record(replayed.results[1])
    assert network["id"] != 9
    assert replayed.correspondence.forward[EntityRef(EntityKind.NETWORK, 9)] == EntityRef(
        EntityKind.NETWORK, network["id"]
    )
    assert replayed.correspondence.forward[EntityRef(EntityKind.ORDER, 8123)] == EntityRef(
        EntityKind.ORDER, created_order["id"]
    )
    assert replayed.correspondence.forward[EntityRef(EntityKind.LINE_ITEM, 8456)] == EntityRef(
        EntityKind.LINE_ITEM, created_line["id"]
    )
    (held_order,) = target.select("OrderService", "getOrdersByStatement", f"id = {created_order['id']}")
    (held_line,) = target.select("LineItemService", "getLineItemsByStatement", f"id = {created_line['id']}")
    assert held_order["status"] == "APPROVED"
    assert held_order["advertiserId"] == int(target.advertiser_id)
    assert held_order["traffickerId"] == int(target.trafficker_id)
    assert held_line["orderId"] == created_order["id"]
    assert held_line["targeting"]["inventoryTargeting"]["targetedAdUnits"][0]["adUnitId"] == target.ad_unit_id
    assert [operation.request_body for operation in operations] == original_bodies


def test_an_unmapped_configured_reference_refuses_before_target_calls(approved_native_trace) -> None:
    target, operations = approved_native_trace
    initial = ReplayIdentities(
        configured_reference_facts(700, "unrelated-unit"),
        configured_reference_facts(int(target.advertiser_id), target.ad_unit_id),
    )
    given_events = deepcopy(target.events)

    with pytest.raises(CorrespondenceError, match="unresolved"):
        replay_trace(operations, target, identities=initial)

    assert target.events == given_events


@pytest.fixture
def recorded_approved_trace(local_origin_tls, tmp_path: Path):
    """Recapture the deidentified fd69133e shape, not fabricated capture metadata."""
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/gam_identity/approved_order_fd69133e.json").read_text())
    replies = []
    calls = []
    for operation in fixture["operations"]:
        service, method = operation["service"], operation["operation"]
        request = decode_body(service, method, operation["request_body"])
        calls.append((service, method, request_arguments(request)))
        envelope, empty = _envelope(service)
        envelope.replace(empty, etree.fromstring(operation["response_body"].encode()))
        replies.append((service, etree.tostring(envelope)))
    _program_sequence(local_origin_tls, replies)
    report = tmp_path / "recorded-shape"
    result = _run_probe(
        local_origin_tls,
        report,
        service="UserService",
        program=CLIENT
        + """
services = {sys.argv[2]: service}
for name, operation, args in json.loads(sys.argv[3]):
    if name not in services:
        services[name] = client.GetService(name, server=sys.argv[1])
    getattr(services[name], operation)(*args)
print('native-recorded-shape-completed')
""",
        arguments=[json.dumps(calls)],
    )
    assert "native-recorded-shape-completed" in result.stdout
    _assert_private(result, report)
    operations = read_capture(report, "tls-probe", writer_id="probe", writer="support")
    assert len(operations) == 6
    assert len([request for request in local_origin_tls.requests if request.method == "POST"]) == 6
    for actual, expected in zip(operations, fixture["operations"], strict=True):
        assert (actual.service, actual.operation) == (expected["service"], expected["operation"])
        # The golden shape comes from the original application artifact. This
        # independently catches any field dropped by preparation or capture.
        assert [node.tag for node in etree.fromstring(actual.request_body.encode()).iter()] == expected[
            "request_presence"
        ]
        assert [node.tag for node in etree.fromstring(actual.response_body.encode()).iter()] == expected[
            "response_presence"
        ]
    return operations


def _non_reference_differences(expected: object, actual: object, references: set[ValuePath]) -> list[ValueDifference]:
    return [difference for difference in value_differences(expected, actual) if difference[0] not in references]


def test_recorded_server_managed_fields_do_not_prevent_independent_identity(
    recorded_approved_trace, tmp_path: Path
) -> None:
    operations = recorded_approved_trace
    order_input = etree.fromstring(operations[2].request_body.encode())
    order_reply = etree.fromstring(operations[2].response_body.encode())
    line_input = etree.fromstring(operations[3].request_body.encode())
    line_reply = etree.fromstring(operations[3].response_body.encode())
    assert order_input.find(".//{*}totalBudget/{*}microAmount").text == "5000000000"
    assert order_reply.find(".//{*}totalBudget/{*}microAmount").text == "0"
    assert line_input.find(".//{*}status").text == "READY"
    assert line_reply.find(".//{*}status").text == "DRAFT"
    original_bodies = [(operation.request_body, operation.response_body) for operation in operations]
    target = GamContract(live=False)
    try:
        identities = ReplayIdentities(
            configured_reference_facts(700, "001"),
            configured_reference_facts(int(target.advertiser_id), target.ad_unit_id),
        )

        actual = replay_trace(operations, target, identities=identities)

        assert actual.correspondence is not None
        (order,) = rows(actual.results[2])
        (line,) = rows(actual.results[3])
        assert actual.correspondence.forward[EntityRef(EntityKind.ORDER, 8123)] == EntityRef(
            EntityKind.ORDER, order["id"]
        )
        assert actual.correspondence.forward[EntityRef(EntityKind.LINE_ITEM, 8456)] == EntityRef(
            EntityKind.LINE_ITEM, line["id"]
        )
        assert record(actual.results[4])["numChanges"] == 1
        (read_line,) = rows(record(actual.results[5])["results"])
        assert read_line["id"] == line["id"] and read_line["orderId"] == order["id"]
        # Identity normalization must preserve EVERY nonreference difference,
        # including budget/status. This does not prescribe the stand-in's values:
        # a later model repair may legitimately make a difference disappear.
        for index, kind in [(2, EntityKind.ORDER), (3, EntityKind.LINE_ITEM)]:
            operation = operations[index]
            expected = wire_value(
                decode_body(operation.service, operation.operation, operation.response_body, response=True)
            )
            before = wire_value(render_outcome(operation.service, operation.operation, actual.results[index]))
            prefix = (f"{operation.operation}Response", "rval", 0)
            row = before[prefix[0]]["rval"][0]
            references = reference_paths(kind, row, prefix=prefix)
            after = rewrite_references(before, references, actual.correspondence, reverse=True)
            paths = {
                path
                for reference in references
                for path in (reference.path, reference.lexical_path)
                if path is not None
            }
            assert _non_reference_differences(expected, before, paths) == _non_reference_differences(
                expected, after, paths
            )
        assert [(operation.request_body, operation.response_body) for operation in operations] == original_bodies
    finally:
        target.close(tmp_path / "recorded-target.json")


def test_current_user_and_network_keep_their_own_ids_and_configured_metadata(recorded_approved_trace, tmp_path) -> None:
    from tests.helpers.gam_client import GamReferenceProfile
    from tests.helpers.gam_parity import assert_operation_outcome

    # These are independently authored directory fixtures for the deidentified peer.
    # No value is taken from the calls being replayed.
    profile = GamReferenceProfile.from_directory(
        user={
            "id": 41,
            "name": "fixture-user",
            "email": "fixture@example.test",
            "roleId": 9001,
            "roleName": "Administrator",
            "isActive": True,
            "isServiceAccount": False,
        },
        network={
            "id": 9,
            "displayName": "fixture-network",
            "networkCode": "101",
            "propertyCode": "ca-pub-fixture",
            "timeZone": "America/Los_Angeles",
            "currencyCode": "USD",
            "effectiveRootAdUnitId": "001",
            "isTest": True,
        },
    )
    target = GamContract(live=False, reference_profile=profile)
    try:
        # Only the two singleton reads are needed for this fixture.
        current = recorded_approved_trace[:2]
        replayed = replay_trace(current, target, identities=ReplayIdentities((), ()))
        assert replayed.correspondence is not None
        for operation, outcome, peer_id in zip(current, replayed.results, (41, 9), strict=True):
            assert record(outcome)["id"] != peer_id
            assert_operation_outcome(operation, outcome, replayed.correspondence)
        # A misconfigured network still fails on its property, even after its ID maps.
        network = mutable_soap_value(replayed.results[1])
        network["propertyCode"] = "ca-pub-different"
        with pytest.raises(AssertionError, match="propertyCode"):
            assert_operation_outcome(current[1], network, replayed.correspondence)
    finally:
        target.close(tmp_path / "configured-target.json")


def test_server_managed_values_cannot_invent_a_unique_duplicate_counterpart(local_origin_tls, tmp_path: Path) -> None:
    target = GamContract(live=False)
    first = {
        "name": "duplicate",
        "advertiserId": 700,
        "traffickerId": 41,
        "totalBudget": {"currencyCode": "USD", "microAmount": 5_000_000_000},
    }
    second = {**first, "totalBudget": {"currencyCode": "USD", "microAmount": 6_000_000_000}}
    observed = _codec_exchange(
        local_origin_tls,
        tmp_path / "duplicates",
        "OrderService",
        "createOrders",
        [[first, second]],
        [
            {**payload, "id": identifier, "totalBudget": {"currencyCode": "USD", "microAmount": 0}}
            for identifier, payload in [(8123, first), (8124, second)]
        ],
    )
    initial = ReplayIdentities(
        (*configured_reference_facts(700, "001"), IdentityFact(EntityRef(EntityKind.USER, 41), {"role": "given-user"})),
        (
            *configured_reference_facts(int(target.advertiser_id), target.ad_unit_id),
            IdentityFact(EntityRef(EntityKind.USER, int(target.trafficker_id)), {"role": "given-user"}),
        ),
    )
    given_events = deepcopy(target.events)
    try:
        with pytest.raises(CorrespondenceError, match="ambiguous") as failure:
            replay_trace([observed], target, identities=initial)

        assert failure.value.actual == 2
        assert target.events == given_events
    finally:
        target.close(tmp_path / "duplicate-target.json")
