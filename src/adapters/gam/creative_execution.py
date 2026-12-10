"""Per-size GAM trafficking with scoped association reads and review holds."""

from builtins import ExceptionGroup
from collections.abc import Sequence
from contextlib import ExitStack
from copy import deepcopy
from typing import Any, cast

from pydantic import ValidationError
from zeep.helpers import serialize_object

from src.adapters.gam.buy_execution import _id, _matches, _select
from src.adapters.gam.client import GAMClientManager, safe_get
from src.adapters.gam.creative_plan import (
    GAMCreativeAssociationIntent,
    GAMCreativePlan,
    placeholder_sizes,
    plan_gam_creatives,
)
from src.adapters.gam.update_execution import (
    GAMRecord,
    _order,
    _read_one,
    _restoration_details,
    _restore_vendor_fields,
    _set,
    _write_fields,
)
from src.adapters.gam.utils.error_handler import GAM_CALL_ERRORS, map_gam_exception
from src.adapters.gam_implementation_config_schema import GAMProductConfig
from src.core.adapter_transaction import register_vendor_rollback
from src.core.adapter_types import (
    AssignmentToTraffic,
    CreativeTrafficFailure,
    CreativeTrafficSuccess,
    HeldAssociation,
    Placement,
    PlanRefusal,
    PlatformCreative,
    TraffickedCreative,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPAdapterError, AdCPInternalError, AdCPSalesAgentError
from src.core.traffic_carrier import TrafficSize


class GAMResolvedCreativePlan(GAMCreativePlan):
    existing_associations: tuple[dict[str, Any], ...]
    release_associations: tuple[HeldAssociation, ...]
    replaced_associations: tuple[HeldAssociation, ...]
    targeting_names: dict[str, dict[str, str]]
    manual_rotation_ids: tuple[str, ...]


def _associations(manager: GAMClientManager, line_item_id: str) -> list[object]:
    builder = (
        manager.get_statement_builder()
        .Where("lineItemId = :lineItemId")
        .WithBindVariable("lineItemId", int(line_item_id))
        .OrderBy("creativeId", ascending=True)
        .Limit(500)
    )
    offset = 0
    rows: list[object] = []
    service = manager.get_service("LineItemCreativeAssociationService")
    while True:
        page = service.getLineItemCreativeAssociationsByStatement(builder.Offset(offset).ToStatement())
        batch = safe_get(page, "results") or []
        total = safe_get(page, "totalResultSetSize")
        if total is None or not batch and offset < int(total):
            raise AdCPAdapterError(field="associations")
        rows.extend(batch)
        offset += len(batch)
        if offset >= int(total):
            return rows


def _association_fields(row: object) -> dict[str, Any]:
    fields = ("lineItemId", "creativeId", "status", "manualCreativeRotationWeight", "targetingName", "sizes")
    return {field: deepcopy(safe_get(row, field)) for field in fields if safe_get(row, field) is not None}


def _review_facts(
    placed: Placement,
    assignment: AssignmentToTraffic,
    line_id: str,
    rows: Sequence[object],
    planned: GAMCreativePlan,
) -> tuple[list[HeldAssociation], list[HeldAssociation], list[HeldAssociation]]:
    identity = assignment.creative.creative_id
    existing_ids = {str(safe_get(row, "creativeId")) for row in rows}
    active_ids = {str(safe_get(row, "creativeId")) for row in rows if safe_get(row, "status") == "ACTIVE"}
    known = {value.platform_creative_id for value in assignment.platform_creatives}
    prior_holds = [
        hold
        for hold in placed.held_associations
        if hold.package_id == assignment.package_id
        and hold.creative_id == identity
        and hold.line_item_id == line_id
        and hold.platform_creative_id in existing_ids
    ]
    retained = {
        intent.platform_creative_id
        for intent in planned.creatives
        if intent.creative_id == identity and intent.platform_creative_id is not None
    }
    selected = active_ids & (known - retained if assignment.serving else known)
    observed = [
        HeldAssociation(
            package_id=assignment.package_id,
            creative_id=identity,
            line_item_id=line_id,
            platform_creative_id=platform_id,
        )
        for platform_id in sorted(selected)
    ]
    return ([], prior_holds, observed) if assignment.serving else (prior_holds + observed, [], [])


def _placement_route(placed: Placement, assignment: AssignmentToTraffic, line: object) -> str | ErrorProblem | None:
    if not assignment.placement_refs:
        return None
    routes = {safe_get(row, "name") for row in safe_get(line, "creativeTargetings") or ()}
    requested = [ref.placement_id for ref in assignment.placement_refs]
    config = placed.product_configs.get(assignment.package_id)
    aliases = (
        {rule.placement_id: rule.targeting_name for rule in config.placement_targeting}
        if isinstance(config, GAMProductConfig)
        else {}
    )
    names = {aliases.get(placement) for placement in requested}
    if len(names) != 1 or None in names or not names.issubset(routes):
        return ErrorProblem(
            code=ErrorCode.UNSUPPORTED_FEATURE,
            field="placement_refs",
            package_id=assignment.package_id,
            rejected_value=requested,
        )
    return next(iter(names))


def _resolve_booked_slots(
    placed: Placement, assignments: Sequence[AssignmentToTraffic], manager: GAMClientManager
) -> tuple[Placement, dict[str, object]]:
    """Resolve unknown historical slot receipts from the scoped booked line, never product defaults."""
    sizes = dict(placed.line_item_creative_sizes or {})
    unknown = {
        line_id
        for assignment in assignments
        for line_id in placed.line_items.get(assignment.package_id, ())
        if line_id not in sizes
    }
    if not unknown:
        return placed, {}
    _order(manager, placed)
    lines: dict[str, object] = {identity: _read_one(manager, placed, identity) for identity in sorted(unknown)}
    sizes.update(
        {identity: placeholder_sizes(safe_get(line, "creativePlaceholders") or ()) for identity, line in lines.items()}
    )
    return placed.model_copy(update={"line_item_creative_sizes": sizes}), lines


def _resolve_platform_sizes(
    placed: Placement, assignments: Sequence[AssignmentToTraffic], manager: GAMClientManager
) -> tuple[AssignmentToTraffic, ...]:
    """Legacy scalar receipts identify a held creative; its size comes from that object."""
    sizes: dict[str, TrafficSize] = {}
    resolved = []
    for assignment in assignments:
        platforms = []
        for platform in assignment.platform_creatives:
            if platform.size is None:
                identity = platform.platform_creative_id
                if identity not in sizes:
                    row = _creative_row(manager, placed.advertiser_id, identity)
                    size = safe_get(row, "size")
                    try:
                        sizes[identity] = TrafficSize(width=safe_get(size, "width"), height=safe_get(size, "height"))
                    except ValidationError as fault:
                        raise AdCPAdapterError(field="platform_creative_id", internal_detail=fault) from fault
                platform = platform.model_copy(update={"size": sizes[identity]})
            platforms.append(platform)
        resolved.append(assignment.model_copy(update={"platform_creatives": tuple(platforms)}))
    return tuple(resolved)


def plan_creatives(
    placed: Placement, assignments: Sequence[AssignmentToTraffic], manager: GAMClientManager
) -> GAMResolvedCreativePlan | PlanRefusal:
    placed, resolved_lines = _resolve_booked_slots(placed, assignments, manager)
    legacy_sizes = any(platform.size is None for group in assignments for platform in group.platform_creatives)
    if legacy_sizes and not resolved_lines:
        _order(manager, placed)
    if legacy_sizes:
        assignments = _resolve_platform_sizes(placed, assignments, manager)
    planned = plan_gam_creatives(placed, assignments)
    if isinstance(planned, PlanRefusal):
        return planned
    if not resolved_lines and not legacy_sizes:
        _order(manager, placed)
    existing: list[dict[str, Any]] = []
    held: list[HeldAssociation] = []
    releases: list[HeldAssociation] = []
    replaced: list[HeldAssociation] = []
    names: dict[str, dict[str, str]] = {}
    problems = []
    for assignment in assignments:
        for line_id in placed.line_items[assignment.package_id]:
            line = resolved_lines.get(line_id)
            if line is None:
                line = _read_one(manager, placed, line_id)
            rows = _associations(manager, line_id)
            existing.extend(_association_fields(row) for row in rows)
            suppress, release, retire = _review_facts(placed, assignment, line_id, rows, planned)
            held.extend(suppress)
            releases.extend(release)
            replaced.extend(retire)
            route = _placement_route(placed, assignment, line)
            if isinstance(route, ErrorProblem):
                problems.append(route)
            elif route is not None:
                names.setdefault(line_id, {})[assignment.creative.creative_id] = route
    if problems:
        return PlanRefusal(problems=tuple(problems))
    return GAMResolvedCreativePlan(
        connection_id=planned.connection_id,
        media_buy_id=planned.media_buy_id,
        advertiser_id=planned.advertiser_id,
        order_id=planned.order_id,
        creatives=planned.creatives,
        associations=planned.associations,
        held_associations=tuple(dict.fromkeys(held)),
        existing_associations=tuple(existing),
        release_associations=tuple(releases),
        replaced_associations=tuple(replaced),
        targeting_names=names,
        manual_rotation_ids=tuple(sorted({a.line_item_id for a in planned.associations if a.weight is not None})),
    )


def _association_action(manager: GAMClientManager, line_id: str, creative_id: str, *, active: bool) -> None:
    service = manager.get_service("LineItemCreativeAssociationService")
    builder = manager.get_statement_builder().Where("lineItemId = :line AND creativeId = :creative")
    builder.WithBindVariable("line", int(line_id)).WithBindVariable("creative", int(creative_id))
    action = "ActivateLineItemCreativeAssociations" if active else "DeactivateLineItemCreativeAssociations"
    service.performLineItemCreativeAssociationAction({"xsi_type": action}, builder.ToStatement())
    matching = [row for row in _associations(manager, line_id) if str(safe_get(row, "creativeId")) == creative_id]
    expected = "ACTIVE" if active else "INACTIVE"
    if len(matching) != 1 or safe_get(matching[0], "status") != expected:
        raise AdCPAdapterError(field="association")


def _restore_association(manager: GAMClientManager, row: dict[str, Any]) -> None:
    service = manager.get_service("LineItemCreativeAssociationService")
    fields = deepcopy(row)
    fields.pop("status", None)
    service.updateLineItemCreativeAssociations([fields])
    _association_action(manager, str(row["lineItemId"]), str(row["creativeId"]), active=row.get("status") == "ACTIVE")


def _creative_row(manager: GAMClientManager, advertiser_id: str, identity: str) -> GAMRecord:
    rows = _select(
        manager,
        "CreativeService",
        "getCreativesByStatement",
        "id = :id AND advertiserId = :advertiserId",
        id=int(identity),
        advertiserId=int(advertiser_id),
    )
    if len(rows) != 1:
        raise AdCPAdapterError(field="platform_creative_id")
    return cast(GAMRecord, rows[0])


def _restore_creative(
    manager: GAMClientManager,
    plan: GAMResolvedCreativePlan,
    identity: str,
    before: dict[str, Any],
    attempted: dict[str, Any],
) -> None:
    with _restoration_details(identity, before, attempted, kind="creative"):
        _restore_vendor_fields(
            lambda: _creative_row(manager, plan.advertiser_id, identity),
            lambda row: manager.get_service("CreativeService").updateCreatives([row]),
            before,
            attempted,
        )


def _creative(manager: GAMClientManager, plan: GAMResolvedCreativePlan, index: int, undo: ExitStack) -> str:
    intent = plan.creatives[index]
    service = manager.get_service("CreativeService")
    # A missing receipt can recover this order's upload after a lost response.
    # Buyers sharing an advertiser may use the same creative ID and content.
    name = f"AdCP {plan.order_id} {intent.content_hash} {intent.creative_id}"[:255]
    if intent.platform_creative_id is not None:
        identity = intent.platform_creative_id
        row = _creative_row(manager, plan.advertiser_id, identity)
        if not _matches(intent.creative["size"], safe_get(row, "size")):
            raise AdCPAdapterError(field="platform_creative_id")
        expected = {**intent.creative, **({"name": name} if intent.bundle is not None else {})}
        if intent.update_existing and not _matches(expected, row):
            fields = deepcopy(intent.creative)
            fields.pop("xsi_type", None)
            if intent.bundle is not None:
                fields["html5Asset"]["assetByteArray"] = intent.bundle
                fields["name"] = name
            # Each GetService call builds its own Zeep classes. Journal the held field values
            # so compensation can compare them with the next service's readback.
            before = {field: serialize_object(safe_get(row, field)) for field in fields}
            undo.callback(_restore_creative, manager, plan, identity, before, deepcopy(fields))
            for field, value in fields.items():
                _set(row, field, value)
            service.updateCreatives([row])
            if not _matches(expected, _creative_row(manager, plan.advertiser_id, identity)):
                raise AdCPAdapterError(field="creative")
        return identity
    payload = deepcopy(intent.creative)
    held = _select(
        manager,
        "CreativeService",
        "getCreativesByStatement",
        "name = :name AND advertiserId = :advertiserId",
        name=name,
        advertiserId=int(plan.advertiser_id),
    )
    if len(held) > 1:
        raise AdCPAdapterError(field="creative")
    if held:
        return _id(held[0])
    if intent.bundle is not None:
        payload["html5Asset"]["assetByteArray"] = intent.bundle
    payload.update(name=name, advertiserId=int(plan.advertiser_id))
    reply = service.createCreatives([payload])
    if not reply or len(reply) != 1:
        raise AdCPAdapterError(field="creative")
    return _id(reply[0])


def _matching_association(manager: GAMClientManager, line_id: str, identity: str) -> object | None:
    rows = [row for row in _associations(manager, line_id) if str(safe_get(row, "creativeId")) == identity]
    if len(rows) > 1:
        raise AdCPAdapterError(field="association")
    return rows[0] if rows else None


def _deactivate_created(manager: GAMClientManager, line_id: str, identity: str) -> None:
    # A complete read proving absence also proves there is no association to undo.
    if _matching_association(manager, line_id, identity) is not None:
        _association_action(manager, line_id, identity, active=False)


def _set_serving(manager: GAMClientManager, hold: HeldAssociation, undo: ExitStack, *, active: bool) -> None:
    prior = _matching_association(manager, hold.line_item_id, hold.platform_creative_id)
    if prior is None:
        raise AdCPAdapterError(field="association")
    previous = safe_get(prior, "status") == "ACTIVE"
    if previous != active:
        undo.callback(_association_action, manager, hold.line_item_id, hold.platform_creative_id, active=previous)
        _association_action(manager, hold.line_item_id, hold.platform_creative_id, active=active)


def _association_payload(
    plan: GAMResolvedCreativePlan, association: GAMCreativeAssociationIntent, identity: str
) -> dict[str, Any]:
    creative_id = plan.creatives[association.creative_index].creative_id
    fields: dict[str, Any] = {"lineItemId": int(association.line_item_id), "creativeId": int(identity)}
    if association.weight is not None:
        fields["manualCreativeRotationWeight"] = association.weight
    targeting_name = plan.targeting_names.get(association.line_item_id, {}).get(creative_id)
    if targeting_name is not None:
        fields["targetingName"] = targeting_name
    return fields


def _write_association(
    manager: GAMClientManager,
    plan: GAMResolvedCreativePlan,
    association: GAMCreativeAssociationIntent,
    identity: str,
    undo: ExitStack,
) -> None:
    service = manager.get_service("LineItemCreativeAssociationService")
    if association.line_item_id in plan.manual_rotation_ids:
        placed = Placement(
            connection_id=plan.connection_id,
            media_buy_id=plan.media_buy_id,
            advertiser_id=plan.advertiser_id,
            order_id=plan.order_id,
            line_items={association.package_id: (association.line_item_id,)},
        )
        _write_fields(manager, placed, association.line_item_id, {"creativeRotationType": "MANUAL"}, undo)
    prior = _matching_association(manager, association.line_item_id, identity)
    fields = _association_payload(plan, association, identity)
    if prior is None:
        undo.callback(_deactivate_created, manager, association.line_item_id, identity)
        service.createLineItemCreativeAssociations([fields])
    elif any(not _matches(value, safe_get(prior, field)) for field, value in fields.items()):
        undo.callback(_restore_association, manager, _association_fields(prior))
        service.updateLineItemCreativeAssociations([fields])
    observed = _matching_association(manager, association.line_item_id, identity)
    if observed is None or any(not _matches(value, safe_get(observed, field)) for field, value in fields.items()):
        raise AdCPAdapterError(field="association")
    # Release only this assignment's recorded hold. Existing inactive unrelated
    # associations are never globally activated.
    for hold in plan.release_associations:
        if hold.line_item_id == association.line_item_id and hold.platform_creative_id == identity:
            _set_serving(manager, hold, undo, active=True)


def _assignment_holds(
    holds: Sequence[HeldAssociation], package_id: str, creative_id: str
) -> tuple[HeldAssociation, ...]:
    return tuple(hold for hold in holds if hold.package_id == package_id and hold.creative_id == creative_id)


def _failed_outcome(fault: Exception, undo: ExitStack) -> CreativeTrafficFailure:
    error: AdCPSalesAgentError
    try:
        undo.close()
    except Exception as restoration:
        error = AdCPInternalError(internal_detail=ExceptionGroup("Creative restoration failed", [fault, restoration]))
    else:
        error = (
            fault
            if isinstance(fault, AdCPSalesAgentError)
            else map_gam_exception(fault)
            if isinstance(fault, GAM_CALL_ERRORS)
            else AdCPAdapterError(internal_detail=fault)
        )
    return CreativeTrafficFailure(error=error)


def _traffic_assignment(
    manager: GAMClientManager,
    plan: GAMResolvedCreativePlan,
    associations: Sequence[GAMCreativeAssociationIntent],
    package_id: str,
    creative_id: str,
    ids: dict[int, str],
) -> CreativeTrafficSuccess | CreativeTrafficFailure:
    undo = ExitStack()
    resolved_here: list[int] = []
    platforms = []
    held = _assignment_holds(plan.held_associations, package_id, creative_id)
    try:
        for hold in held:
            _set_serving(manager, hold, undo, active=False)
        for association in associations:
            if association.creative_index not in ids:
                ids[association.creative_index] = _creative(manager, plan, association.creative_index, undo)
                resolved_here.append(association.creative_index)
            identity = ids[association.creative_index]
            intent = plan.creatives[association.creative_index]
            platforms.append(
                PlatformCreative(
                    platform_creative_id=identity, size=TrafficSize.model_validate(intent.creative["size"])
                )
            )
            if association.serving:
                _write_association(manager, plan, association, identity, undo)
        for retired in _assignment_holds(plan.replaced_associations, package_id, creative_id):
            _set_serving(manager, retired, undo, active=False)
    except Exception as fault:
        # Undo may restore old content. Later siblings must resolve this
        # assignment's IDs again; earlier successful assignments remain cached.
        for index in resolved_here:
            ids.pop(index)
        return _failed_outcome(fault, undo)
    register_vendor_rollback(undo.pop_all().close)
    return CreativeTrafficSuccess(
        platform_creatives=tuple(dict.fromkeys(platforms)),
        held_associations=held,
        concept_id=f"gam-order-{plan.order_id}",
        concept_name=f"GAM Order {plan.order_id}",
        concept_source="gam_order",
    )


def execute_creatives(plan: GAMResolvedCreativePlan, manager: GAMClientManager) -> Sequence[TraffickedCreative]:
    ids: dict[int, str] = {}
    groups: dict[tuple[str, str], list[GAMCreativeAssociationIntent]] = {}
    for association in plan.associations:
        creative_id = plan.creatives[association.creative_index].creative_id
        groups.setdefault((association.package_id, creative_id), []).append(association)
    return [
        TraffickedCreative(
            package_id=package_id,
            creative_id=creative_id,
            outcome=_traffic_assignment(manager, plan, associations, package_id, creative_id, ids),
        )
        for (package_id, creative_id), associations in groups.items()
    ]
