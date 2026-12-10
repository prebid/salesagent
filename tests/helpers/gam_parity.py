"""Field-level parity between a scenario's live and replayed owned GAM objects."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.audit.compare_payloads import _display_value, value_differences
from tests.harness.gam_network import OWNED_READS, GamRead, read_owned_state
from tests.helpers.gam_capture import CapturedOperation
from tests.helpers.gam_client import GamReferenceProfile
from tests.helpers.gam_contract import GamContract, entity_kind, record
from tests.helpers.gam_replay import (
    EntityKind,
    EntityRef,
    IdentityCorrespondence,
    IdentityFact,
    PreparedOperation,
    ReferencePath,
    ReplayIdentities,
    align_serving_sizes,
    build_correspondence,
    configured_reference_facts,
    prepare_history,
    reference_paths,
    replay_prepared,
    rewrite_references,
)
from tests.helpers.gam_wsdl import DecodedBody, decode_body, render_outcome, wire_value

if TYPE_CHECKING:
    from tests.harness.gam import GamSellerMixin


def _live_pages(operations: Sequence[CapturedOperation]) -> Iterator[DecodedBody]:
    for operation in operations:
        yield decode_body(operation.service, operation.operation, operation.response_body, response=True)


def _replayed_pages(reads: Sequence[GamRead]) -> Iterator[DecodedBody]:
    for read in reads:
        yield render_outcome(read.service, read.operation, read.response)


def _result(value: dict[str, Any], operation: str) -> Any:
    return value[f"{operation}Response"]["rval"]


def _assert_fields(location: str, expected: object, actual: object) -> None:
    differences = value_differences(expected, actual)
    if differences:
        lines = [
            f"{location} {path!r}: expected {_display_value(was)}, actual {_display_value(now)}"
            for path, was, now in differences
        ]
        raise AssertionError("\n".join(lines))


def _preview_component(row: dict[str, Any]) -> None:
    """Compare every creative preview URL component except Google's issued token."""
    field = row.get("previewUrl")
    if field is None:
        return
    value = field["$text"]
    assert isinstance(value, str) and field["$value"] == value, "previewUrl scalar differs from its lexical value"
    match = re.fullmatch(r"(https://partner\.googleadservices\.com/gampad/ads\?gct=)[A-Za-z0-9_-]+(&.*)", value)
    assert match is not None and "&gct=" not in match[2], "previewUrl lacks one issued GAM preview token"
    field["$text"] = field["$value"] = match[1] + "<issued>" + match[2]


def _held_rows(pages: Iterator[DecodedBody]) -> dict[EntityRef, dict[str, Any]]:
    kinds = {service_operation: EntityKind(kind) for kind, service_operation in OWNED_READS.items()}
    objects: dict[EntityRef, dict[str, Any]] = {}
    for page in pages:
        kind = kinds[page.service, page.operation]
        result = _result(wire_value(page), page.operation)
        for row in result.get("results", []):
            identifier = (
                (row["lineItemId"]["$value"], row["creativeId"]["$value"])
                if kind == EntityKind.ASSOCIATION
                else row["id"]["$value"]
            )
            key = EntityRef(kind, identifier)
            if key in objects:
                raise AssertionError(f"duplicate {kind} {identifier} in {page.service}.{page.operation}")
            objects[key] = row
    return objects


def _location(phase: str, ref: EntityRef) -> str:
    service, operation = OWNED_READS[ref.kind]
    return f"{phase} {service}.{operation} {ref.kind} {ref.identifier!r}"


def assert_held_state(
    phase: str,
    live: Sequence[CapturedOperation],
    replayed: Sequence[GamRead],
    correspondence: IdentityCorrespondence,
) -> None:
    """Match complete populations by identity; compare every field within each row."""
    if not live or not replayed:
        raise AssertionError(f"{phase}: no independent census read on one or both networks")
    expected = _held_rows(_live_pages(live))
    remaining = _held_rows(_replayed_pages(replayed))
    membership: list[str] = []
    for ref, row in expected.items():
        key = correspondence.forward.get(ref)
        if key is None:
            membership.append(f"{_location(phase, ref)}: expected observed object, actual <unmapped>")
            continue
        if key not in remaining:
            membership.append(f"{_location(phase, ref)}: expected observed object, actual <absent>")
            continue
        counterpart = remaining.pop(key)
        paths = reference_paths(key.kind, counterpart)
        actual = rewrite_references(counterpart, paths, correspondence, reverse=True)
        assert isinstance(actual, dict)
        for item in (row, actual):
            align_serving_sizes(key.kind, item)
        if key.kind == EntityKind.CREATIVE:
            _preview_component(row)
            _preview_component(actual)
        _assert_fields(_location(phase, ref), row, actual)
    for extra in remaining:
        membership.append(f"{_location(phase, extra)}: expected <absent>, actual replayed object")
    if membership:
        raise AssertionError("\n".join(membership))


def _align_booked_line_page(operation: CapturedOperation, expected: dict[str, Any], actual: dict[str, Any]) -> None:
    """Match the complete, unordered approval query by its already-correlated line ids."""
    request = decode_body(operation.service, operation.operation, operation.request_body)
    if request.value["filterStatement"]["query"] != "WHERE orderId = :orderId LIMIT 500 OFFSET 0":
        return
    pages = [_result(value, operation.operation) for value in (expected, actual)]
    for page in pages:
        if page["startIndex"]["$value"] != 0 or page["totalResultSetSize"]["$value"] != len(page.get("results", [])):
            return
    for page in pages:
        rows = page.get("results", [])
        identifiers = [row["id"]["$value"] for row in rows]
        if len(set(identifiers)) != len(identifiers):
            raise AssertionError(f"reply {operation.service}.{operation.operation} results contain duplicate line ids")
        # No ORDER BY: runs 7cc6c24b and c94524ef returned opposite creation orders.
        rows.sort(key=lambda row: row["id"]["$value"])


def assert_operation_outcome(
    operation: CapturedOperation, actual_result: object, correspondence: IdentityCorrespondence
) -> None:
    """Retain the complete operation response, replacing only declared counterpart references."""
    service, method = operation.service, operation.operation
    location = f"reply {service}.{method} [{operation.sequence}]"
    expected = decode_body(service, method, operation.response_body, response=True)
    actual = render_outcome(service, method, actual_result)
    wire = wire_value(actual)
    observed = wire_value(expected)
    if expected.fault != actual.fault:
        # A refused create has no counterpart ID. Preserve both genuine outcomes,
        # including the vendor's exact error, before walking entity references.
        _assert_fields(location, observed, wire)
    paths: list[ReferencePath] = []
    kind_name = entity_kind(service, method)
    if kind_name is not None and not actual.fault and not method.startswith("perform"):
        kind = EntityKind(kind_name)
        base = (f"{method}Response", "rval")
        body = _result(wire, method)
        if method.endswith("ByStatement"):
            for index, row in enumerate(body.get("results", [])):
                paths.extend(reference_paths(kind, row, prefix=(*base, "results", index)))
        elif isinstance(body, list):
            for index, row in enumerate(body):
                paths.extend(reference_paths(kind, row, prefix=(*base, index)))
        else:
            paths.extend(reference_paths(kind, body, prefix=base))
    replayed = rewrite_references(wire, paths, correspondence, reverse=True)
    if service == "LineItemService" and method == "getLineItemsByStatement" and not expected.fault and not actual.fault:
        assert isinstance(replayed, dict), f"{location}: replayed response has no page"
        _align_booked_line_page(operation, observed, replayed)
    if (
        kind_name in {"line-item", "association", "creative"}
        and not method.startswith("perform")
        and not expected.fault
        and not actual.fault
    ):
        assert isinstance(replayed, dict)
        for payload in (observed, replayed):
            result = _result(payload, method)
            for row in result.get("results", []) if method.endswith("ByStatement") else result:
                align_serving_sizes(EntityKind(kind_name), row)
                if kind_name == "creative":
                    _preview_component(row)
    _assert_fields(location, observed, replayed)


def _created_ids(operations: Sequence[CapturedOperation]) -> dict[str, list[int]]:
    identifiers: dict[str, list[int]] = {}
    for operation in operations:
        kind = entity_kind(operation.service, operation.operation)
        if operation.fault or not operation.operation.startswith("create"):
            continue
        if kind is None or kind not in OWNED_READS or kind == "association":
            continue
        decoded = decode_body(operation.service, operation.operation, operation.response_body, response=True)
        for row in _result(wire_value(decoded), operation.operation):
            identifiers.setdefault(kind, []).append(row["id"]["$value"])
    return identifiers


_BOOKING_WRITES = {
    ("OrderService", "createOrders"),
    ("LineItemService", "createLineItems"),
    ("OrderService", "performOrderAction"),
    ("CreativeService", "createCreatives"),
    ("CreativeService", "updateCreatives"),
    ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations"),
    ("LineItemCreativeAssociationService", "performLineItemCreativeAssociationAction"),
    ("LineItemCreativeAssociationService", "updateLineItemCreativeAssociations"),
}


def _booking_seconds(operation: CapturedOperation) -> range:
    first, last = operation.request_epoch_ns, operation.response_epoch_ns
    if first is None or last is None:
        raise AssertionError(
            f"{operation.service}.{operation.operation} [{operation.sequence}] lacks a native write window"
        )
    return range(first // 1_000_000_000, last // 1_000_000_000 + 1)


def _booking_differences(
    prepared: Sequence[PreparedOperation],
    held: Sequence[CapturedOperation],
    identities: ReplayIdentities,
    schedule: dict[tuple[str, int], int],
    profile: GamReferenceProfile | None,
    prefix: str,
) -> list[str]:
    current: CapturedOperation | None = None

    def select(operation: CapturedOperation) -> None:
        nonlocal current
        current = operation

    def clock() -> datetime:
        if current is None or (current.boot, current.sequence) not in schedule:
            raise AssertionError("stand-in requested a clock outside an observed booking write")
        return datetime.fromtimestamp(schedule[current.boot, current.sequence], UTC)

    target = GamContract(live=False, reference_profile=profile, clock=clock)
    trace = replay_prepared(prepared, target, identities=identities, before_call=select)
    correspondence = trace.correspondence
    assert correspondence is not None, "replay did not produce identity correspondence"
    differences: list[str] = []
    for (operation, _), result in zip(prepared, trace.results, strict=True):
        try:
            assert_operation_outcome(operation, result, correspondence)
        except AssertionError as error:
            differences.extend(str(error).splitlines())

    current = None
    created = {
        kind: [identifier for ids in names.values() for identifier in ids]
        for kind, names in target.identities.items()
        if kind in OWNED_READS and kind != "association"
    }
    after = read_owned_state(target.call, prefix=prefix, advertiser_id=target.advertiser_id, writer_created_ids=created)
    try:
        assert_held_state("post", held, after.reads, correspondence)
    except AssertionError as error:
        differences.extend(str(error).splitlines())
    return differences


def assert_booking_parity(
    operations: Sequence[CapturedOperation],
    held: Sequence[CapturedOperation],
    identities: ReplayIdentities,
    *,
    profile: GamReferenceProfile | None,
    prefix: str,
) -> None:
    """One independent history must account for every reply and the entire final census.

    GAM exposes whole seconds. A write that straddles the boundary can legally land
    in either second. Replay each possible assignment from the native POST intervals
    into a fresh target. Neither the live replies nor the readback set its clock.
    """
    assert_scenario_parity([operations], held, identities, profile=profile, prefix=prefix)


def assert_scenario_parity(
    windows: Sequence[Sequence[CapturedOperation]],
    held: Sequence[CapturedOperation],
    identities: ReplayIdentities,
    *,
    profile: GamReferenceProfile | None,
    prefix: str,
) -> None:
    prepared = prepare_history(windows)
    writes = [op for op, _ in prepared if (op.service, op.operation) in _BOOKING_WRITES]
    write_seconds = [_booking_seconds(op) for op in writes]
    closest: list[str] | None = None
    for seconds in product(*write_seconds):
        schedule = {(op.boot, op.sequence): second for op, second in zip(writes, seconds, strict=True)}
        differences = _booking_differences(prepared, held, identities, schedule, profile, prefix)
        if not differences:
            return
        if closest is None or len(differences) < len(closest):
            closest = differences

    assert closest is not None, "no possible native booking write times"
    raise AssertionError("\n".join(closest))


def prepare_scenario(env: GamSellerMixin, directory: Path) -> Callable[[Sequence[Sequence[CapturedOperation]]], None]:
    """Observe the empty ownership prefix before the first fixture write and grade before cleanup."""
    owner = env._configured_network()
    network = record(owner.directory_network())
    profile = GamReferenceProfile.from_directory(user=record(owner.directory_user()), network=network)
    target = GamContract(live=False, reference_profile=profile)
    replayed_network = record(target.call("NetworkService", "getCurrentNetwork"))
    identities = ReplayIdentities(
        (
            *configured_reference_facts(
                int(owner.network.advertiser_id), owner.network.ad_unit_ids[0], network_id=network["id"]
            ),
            IdentityFact(EntityRef(EntityKind.USER, int(owner.trafficker_id)), {"role": "current-user"}),
        ),
        (
            *configured_reference_facts(
                int(target.advertiser_id), target.ad_unit_id, network_id=replayed_network["id"]
            ),
            IdentityFact(EntityRef(EntityKind.USER, int(target.trafficker_id)), {"role": "current-user"}),
        ),
    )
    before = owner.raw_census(recorded_creative_ids=env._recorded_creative_ids(), observation_dir=directory / "before")
    before_target = read_owned_state(target.call, prefix=owner.prefix, advertiser_id=target.advertiser_id)
    before_operations = before.native_operations
    if before_operations is None:
        raise AssertionError("pre: no native held-state observation")

    def grade(windows: Sequence[Sequence[CapturedOperation]]) -> None:
        operations = [op for window in windows for op in window]
        # Capture independently while the seller's booking and its orphaned creates are still observable.
        after = owner.raw_census(
            recorded_creative_ids=env._recorded_creative_ids(),
            writer_created_ids=_created_ids(operations),
            observation_dir=directory / "after",
        )
        if after.native_operations is None:
            raise AssertionError("post: no native held-state observation")
        assert_held_state(
            "pre",
            before_operations,
            before_target.reads,
            build_correspondence(identities.observed, identities.replayed),
        )
        assert_scenario_parity(windows, after.native_operations, identities, profile=profile, prefix=owner.prefix)

    return grade
