"""Plan and deliver the creative assignments of a booked buy on their owning connections."""

from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime
from functools import partial
from typing import Any

from adcp.types import PlacementReference as LibraryPlacementReference
from pydantic import TypeAdapter, ValidationError

from src.adapters.base import AdServerAdapter
from src.core.adapter_transaction import vendor_transaction
from src.core.adapter_types import (
    AssignmentToTraffic,
    CreativePlan,
    CreativeTrafficFailure,
    CreativeTrafficSuccess,
    Placement,
    PlanRefusal,
    PlatformCreative,
    TraffickedCreative,
)
from src.core.database.models import Creative, CreativeAssignment
from src.core.database.repositories.creative import CLEARED_TO_SERVE, assignment_terms_of
from src.core.database.repositories.uow import CreativeUoW, MediaBuyUoW
from src.core.errors.details import ErrorProblem, InvalidStateDetails
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPGoneError,
    AdCPPersistedStateError,
    AdCPSalesAgentError,
    adcp_error_for,
    problems_refusal,
)
from src.core.resolved_identity import ResolvedIdentity
from src.core.tools._adapter_audit import adapter_execution_receipt
from src.core.tools._creative_trafficking import CarrierKey, _read_for_push, _with_html5_bundles
from src.core.traffic_carrier import CreativeToTraffic

_CONNECTION_CREATIVES = "platform_creatives_by_connection"
_PLATFORM_CREATIVES = TypeAdapter(tuple[PlatformCreative, ...])


def platform_creatives_for(
    data: dict[str, Any], connection_id: str, *, sole_connection: bool
) -> tuple[PlatformCreative, ...]:
    """A historical scalar identifies a vendor object only on an unambiguous connection."""
    by_connection = data.get(_CONNECTION_CREATIVES)
    if by_connection is not None:
        if not isinstance(by_connection, dict):
            raise AdCPPersistedStateError(field=_CONNECTION_CREATIVES)
        try:
            return _PLATFORM_CREATIVES.validate_python(by_connection.get(connection_id, ()))
        except ValidationError as error:
            raise AdCPPersistedStateError(field=_CONNECTION_CREATIVES, internal_detail=error) from error
    identifier = data.get("ad_server_creative_id")
    if sole_connection and identifier:
        return (
            PlatformCreative(platform_creative_id=identifier, outdated=bool(data.get("ad_server_creative_outdated"))),
        )
    return ()


def record_platform_creatives(
    data: dict[str, Any], connection_id: str, platforms: Sequence[PlatformCreative]
) -> dict[str, Any]:
    """Merge sizes returned on separate packages, retaining the other connections' identifiers."""
    previous = platform_creatives_for(data, connection_id, sole_connection=False)
    by_size = {item.size or item.platform_creative_id: item for item in previous}
    by_size.update((item.size or item.platform_creative_id, item) for item in platforms)
    return {
        **data,
        _CONNECTION_CREATIVES: {**data.get(_CONNECTION_CREATIVES, {}), connection_id: tuple(by_size.values())},
    }


def retain_platform_creatives(prior: dict[str, Any], data: dict[str, Any], *, revised: bool) -> None:
    for key in ("ad_server_creative_id", "ad_server_creative_outdated", _CONNECTION_CREATIVES):
        if key in prior:
            data[key] = prior[key]
    if revised:
        if "ad_server_creative_id" in data:
            data["ad_server_creative_outdated"] = True
        for connection_id in prior.get(_CONNECTION_CREATIVES, {}):
            platforms = platform_creatives_for(prior, connection_id, sole_connection=False)
            data.update(
                record_platform_creatives(
                    data, connection_id, tuple(item.model_copy(update={"outdated": True}) for item in platforms)
                )
            )


def booked_assignment(
    row: CreativeAssignment, carrier: CreativeToTraffic, platforms: tuple[PlatformCreative, ...]
) -> AssignmentToTraffic:
    terms = assignment_terms_of(row)
    refs = terms.placement_refs or [
        LibraryPlacementReference(placement_id=value) for value in (terms.placement_ids or ())
    ]
    return AssignmentToTraffic(
        package_id=row.package_id,
        creative=carrier.model_copy(
            update={"requires_upload": not platforms or any(item.outdated for item in platforms)}
        ),
        weight=terms.weight,
        placement_refs=tuple(refs),
        platform_creatives=platforms,
    )


def traffic_assignments(
    identity: ResolvedIdentity,
    placements: Sequence[Placement],
    adapters: Mapping[str, AdServerAdapter],
    assignments: Mapping[str, Sequence[AssignmentToTraffic]],
) -> dict[str, Sequence[TraffickedCreative]]:
    """Plan all connections before the first write. Match every result to its submitted assignment."""
    plans: dict[str, tuple[Placement, CreativePlan]] = {}
    for placed in placements:
        group = assignments.get(placed.connection_id)
        if not group:
            continue
        plan = adapters[placed.connection_id].plan_creatives(placed, group)
        if isinstance(plan, PlanRefusal):
            raise problems_refusal(plan.problems)
        plans[placed.connection_id] = (placed, plan)

    if set(plans) != {key for key, group in assignments.items() if group}:
        raise AdCPAdapterError()
    results: dict[str, Sequence[TraffickedCreative]] = {}
    for key, (placed, plan) in plans.items():
        group = assignments[key]
        reported = None
        try:
            with adapter_execution_receipt(
                identity,
                connection_id=key,
                media_buy_id=placed.media_buy_id,
                operation="execute_creatives",
                details={
                    "assignments": group,
                    "line_items": placed.line_items,
                    "creative_count": len({item.creative.creative_id for item in group}),
                },
            ):
                executed = adapters[key].execute_creatives(plan)
                expected = sorted((item.package_id, item.creative.creative_id) for item in group)
                if sorted((item.package_id, item.creative_id) for item in executed) != expected:
                    raise AdCPAdapterError()
                reported = executed
                for item in executed:
                    if isinstance(item.outcome, CreativeTrafficFailure):
                        raise item.outcome.error
        except Exception as exc:
            if reported is None:
                fault = CreativeTrafficFailure(error=adcp_error_for(exc))
                reported = [
                    TraffickedCreative(package_id=item.package_id, creative_id=item.creative.creative_id, outcome=fault)
                    for item in group
                ]
        results[key] = reported
    return results


def defer_booked_creative_holds(uow: CreativeUoW, creative: Creative) -> None:
    """Capture the serving revision before sync replaces it. Release its holds only on commit."""
    data = creative.data or {}
    has_scoped_ids = bool(data.get(_CONNECTION_CREATIVES))
    if not (has_scoped_ids or data.get("ad_server_creative_id")):
        return
    booking = uow.join(MediaBuyUoW)
    assert (
        booking.media_buys and booking.placements and booking.products and booking.assignments and booking.connections
    )
    assert uow.creatives is not None
    assignments = booking.assignments.get_by_creative(creative.creative_id)
    for buy_id in sorted({row.media_buy_id for row in assignments if row.principal_id == creative.principal_id}):
        buy = booking.media_buys.get_by_id_or_raise(buy_id)
        if buy.principal_id != creative.principal_id:
            continue
        packages = booking.media_buys.get_packages(buy_id)
        for placement in booking.placements.list_for_buy(buy_id):
            platforms = platform_creatives_for(
                data,
                placement.connection_id,
                sole_connection=not has_scoped_ids and booking.connections.is_only_connection(placement.connection_id),
            )
            rows = [
                row
                for row in assignments
                if row.media_buy_id == buy_id
                and row.principal_id == creative.principal_id
                and row.package_id in placement.line_items
            ]
            if not rows or not platforms:
                continue
            carriers = _read_for_push(booking.products, creative, packages, rows)
            group = tuple(
                booked_assignment(row, carriers[(row.package_id, row.creative_id)], platforms).model_copy(
                    update={"serving": False}
                )
                for row in rows
            )
            uow.creatives.after_commit(
                partial(_hold_booked_assignments, buy.tenant_id, buy.principal_id, buy.account_id, placement, group),
                label="creative_review_ad_server_hold",
            )


def _hold_booked_assignments(
    tenant_id: str, principal_id: str, account_id: str | None, placed: Placement, group: Sequence[AssignmentToTraffic]
) -> None:
    from src.adapters import decode_connection_config
    from src.core.helpers.adapter_helpers import get_adapter
    from src.core.resolved_identity import identity_of

    identity = identity_of(tenant_id, principal_id, account_id)
    with vendor_transaction(), MediaBuyUoW(tenant_id) as uow:
        assert uow.creatives is not None and uow.connections is not None and uow.placements is not None
        row = uow.creatives.get_by_id(group[0].creative.creative_id, principal_id, lock=True)
        if row is None or row.status in CLEARED_TO_SERVE:
            return
        key = placed.connection_id
        current = uow.placements.get(placed.media_buy_id, key)
        if current is None:
            raise AdCPPersistedStateError(field="connection_id")
        adapter = get_adapter(identity, uow.connections.get_snapshot(key, decode_config=decode_connection_config))
        reported = traffic_assignments(identity, (current,), {key: adapter}, {key: group})[key]
        uow.placements.record_creative_holds(current, reported)
    for result in reported:
        if isinstance(result.outcome, CreativeTrafficFailure):
            raise result.outcome.error


def _merge_creative_enrichment(
    existing_data: dict | None, result: CreativeTrafficSuccess, *, sole_connection: bool
) -> dict:
    """Preserve a buyer's concept and an unambiguous legacy identifier on existing creatives."""
    data = dict(existing_data or {})
    if sole_connection and result.platform_creatives:
        if not data.get("ad_server_creative_id"):
            data["ad_server_creative_id"] = result.platform_creatives[0].platform_creative_id
        data.pop("ad_server_creative_outdated", None)
    if result.concept_id and not data.get("concept_id"):
        data.update(
            concept_id=result.concept_id,
            concept_name=result.concept_name,
            concept_source=result.concept_source or "adapter_enrichment",
        )
    return data


def _unavailable_creatives(identifiers: set[str]) -> AdCPGoneError:
    return AdCPGoneError(
        details=InvalidStateDetails(
            problems=[ErrorProblem(subject_type="creative", subject_id=key) for key in sorted(identifiers)]
        )
    )


def _read_booked_assignments(
    tenant_id: str,
    media_buy_id: str,
    principal_id: str,
    placements: Sequence[Placement],
    carriers: Mapping[CarrierKey, CreativeToTraffic],
    expected_revisions: Mapping[str, datetime | None] | None,
    unit: MediaBuyUoW | None,
) -> tuple[dict[str, list[AssignmentToTraffic]], Mapping[str, datetime | None], bool]:
    """Pair each authorized, cleared assignment with its own vendor objects."""
    owners: dict[str, list[str]] = {}
    for placed in placements:
        for package_id in placed.line_items:
            owners.setdefault(package_id, []).append(placed.connection_id)
    ids = sorted({creative_id for _, creative_id in carriers})
    groups: dict[str, list[AssignmentToTraffic]] = {}
    with nullcontext(unit) if unit is not None else MediaBuyUoW(tenant_id) as uow:
        assert uow.creatives is not None and uow.assignments is not None and uow.connections is not None
        creatives = {row.creative_id: row for row in uow.creatives.get_by_ids(ids, principal_id)}
        revisions = {key: row.updated_at for key, row in creatives.items()}
        sole = len(placements) == 1 and uow.connections.is_only_connection(placements[0].connection_id)
        matched: set[CarrierKey] = set()
        for row in uow.assignments.get_by_media_buy(media_buy_id):
            carrier = carriers.get((row.package_id, row.creative_id))
            if carrier is None or row.principal_id != principal_id:
                continue
            creative = creatives.get(row.creative_id)
            if creative is None:
                raise AdCPPersistedStateError(field="creative_id")
            if creative.status not in CLEARED_TO_SERVE:
                continue
            matched.add((row.package_id, row.creative_id))
            connections = owners.get(row.package_id)
            if not connections:
                raise AdCPPersistedStateError(field="connection_id")
            for owner in connections:
                platforms = platform_creatives_for(creative.data or {}, owner, sole_connection=sole)
                groups.setdefault(owner, []).append(booked_assignment(row, carrier, platforms))

    if expected_revisions is not None:
        unavailable = {creative_id for _, creative_id in set(carriers) - matched}
        changed = {key for key, revision in expected_revisions.items() if revisions.get(key) != revision}
        if unavailable or changed:
            raise _unavailable_creatives(unavailable | changed)
    return groups, revisions, sole


async def deliver_booked_creatives(
    identity: ResolvedIdentity,
    media_buy_id: str,
    placements: Sequence[Placement],
    adapters: Mapping[str, AdServerAdapter],
    carriers: Mapping[CarrierKey, CreativeToTraffic],
    *,
    expected_revisions: Mapping[str, datetime | None] | None = None,
    collect_failures: bool = False,
    uow: MediaBuyUoW | None = None,
) -> dict[CarrierKey, AdCPSalesAgentError]:
    """Deliver committed assignments on their original orders and record every vendor's results."""
    if not carriers:
        return {}
    tenant_id = identity.tenant_id
    principal_id = identity.principal.principal_id
    groups, revisions, sole = _read_booked_assignments(
        tenant_id, media_buy_id, principal_id, placements, carriers, expected_revisions, uow
    )
    for owner, group in groups.items():
        filled = await _with_html5_bundles(
            adapters[owner], {(item.package_id, item.creative.creative_id): item.creative for item in group}, ()
        )
        groups[owner] = [
            item.model_copy(update={"creative": filled[(item.package_id, item.creative.creative_id)]}) for item in group
        ]
    failures: dict[CarrierKey, AdCPSalesAgentError] = {}
    # Booking already owns both transactions. A standalone push owns its undo
    # callbacks until the seller has committed the enrichment and hold records.
    with (
        nullcontext() if uow is not None else vendor_transaction(),
        nullcontext(uow) if uow is not None else MediaBuyUoW(tenant_id) as unit,
    ):
        assert unit.creatives is not None and unit.placements is not None
        locked = {}
        for key in sorted({item.creative.creative_id for group in groups.values() for item in group}):
            current = unit.creatives.get_by_id(key, principal_id, lock=True)
            revision = (expected_revisions or revisions)[key]
            if current is None or current.updated_at != revision or current.status not in CLEARED_TO_SERVE:
                raise _unavailable_creatives({key})
            locked[key] = current
        # A review may have recorded its holds after the caller first read the buy.
        # Read the serving facts again under the same creative locks used for delivery.
        current_placements = {placed.connection_id: placed for placed in unit.placements.list_for_buy(media_buy_id)}
        for connection_id, results in traffic_assignments(
            identity, tuple(current_placements.values()), adapters, groups
        ).items():
            unit.placements.record_creative_holds(current_placements[connection_id], results)
            for result in results:
                outcome = result.outcome
                if isinstance(outcome, CreativeTrafficFailure):
                    failures[(result.package_id, result.creative_id)] = outcome.error
                    continue
                current = locked[result.creative_id]
                data = record_platform_creatives(current.data or {}, connection_id, outcome.platform_creatives)
                unit.creatives.update_data(current, _merge_creative_enrichment(data, outcome, sole_connection=sole))
    if failures and not collect_failures:
        raise next(iter(failures.values()))
    return failures
