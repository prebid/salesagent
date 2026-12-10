"""Shared execution of an advertiser campaign with one vendor flight per package."""

from builtins import ExceptionGroup
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import AwareDatetime, JsonValue

from src.adapters.vendor_http import VendorHttpClient
from src.core.adapter_transaction import register_vendor_rollback
from src.core.adapter_types import (
    Activate,
    AssignmentToTraffic,
    Budget,
    Cancel,
    CreativePlan,
    PackageChange,
    PartialPlacementFault,
    Pause,
    Placement,
    Plan,
    PlanRefusal,
    UpdatePlan,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPAdapterError, AdCPConfigurationError, AdCPInternalError, AdCPSalesAgentError


class CampaignFlightPlan(Plan):
    connection_id: str
    media_buy_id: str
    advertiser_id: str
    start_time: AwareDatetime | Literal["asap"]
    campaign: dict[str, JsonValue]
    flights: dict[str, dict[str, JsonValue]]


def refusal(field: str, package_id: str | None = None, *, configuration: bool = False) -> ErrorProblem:
    return ErrorProblem(
        code=ErrorCode.CONFIGURATION_ERROR if configuration else ErrorCode.UNSUPPORTED_FEATURE,
        field=field,
        subject_type="package" if package_id else None,
        subject_id=package_id,
    )


def identifier(row: Mapping[str, Any], key: str) -> int:
    value = row[key]
    if type(value) is not int or value <= 0:
        raise AdCPConfigurationError(field=key)
    return value


def creative_deadline(created: object) -> datetime | None:
    """Two days from the vendor's booking timestamp when its response supplies one."""
    if not isinstance(created, str):
        return None
    try:
        anchor = datetime.fromisoformat(created)
    except ValueError:
        return None
    return anchor + timedelta(days=2) if anchor.tzinfo is not None else None


def book_flights(
    plan: CampaignFlightPlan,
    *,
    id_key: str,
    name_key: str,
    created_key: str,
    find_campaigns: Callable[[], Iterable[dict[str, Any]]],
    find_flights: Callable[[int], Iterable[dict[str, Any]]],
    create_campaign: Callable[[], dict[str, Any]],
    create_flight: Callable[[dict[str, JsonValue], int, datetime], dict[str, Any]],
    undo: Callable[[int], object],
) -> Placement:
    def existing() -> dict[str, Any] | None:
        matches = [row for row in find_campaigns() if row[name_key] == plan.campaign[name_key]]
        if len(matches) > 1:
            raise AdCPConfigurationError(field="campaign_id")
        return matches[0] if matches else None

    def placement(order: int, lines: dict[str, tuple[str, ...]]) -> Placement:
        return Placement(
            connection_id=plan.connection_id,
            media_buy_id=plan.media_buy_id,
            advertiser_id=plan.advertiser_id,
            order_id=str(order),
            creative_deadline=creative_deadline(campaign.get(created_key) if campaign else None),
            line_items=lines,
        )

    campaign = existing()
    order_id = identifier(campaign, id_key) if campaign else None
    lines: dict[str, tuple[str, ...]] = {}
    if order_id is not None:
        rows = list(find_flights(order_id))
        for package_id, flight in plan.flights.items():
            owned = [row for row in rows if row[name_key] == flight[name_key]]
            if len(owned) != 1:
                raise AdCPConfigurationError(field="flight_id")
            lines[package_id] = (str(identifier(owned[0], id_key)),)
        return placement(order_id, lines)

    start = datetime.now(UTC) if plan.start_time == "asap" else plan.start_time.astimezone(UTC)
    try:
        campaign = create_campaign()
        order_id = identifier(campaign, id_key)
        for package_id, flight in plan.flights.items():
            row = create_flight(flight, order_id, start)
            lines[package_id] = (str(identifier(row, id_key)),)
    except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as cause:
        partial = None
        try:
            if order_id is None:
                campaign = existing()
                order_id = identifier(campaign, id_key) if campaign else None
            if order_id is not None:
                partial = placement(order_id, lines)
                undo(order_id)
        except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as restoration:
            fault = PartialPlacementFault(
                ExceptionGroup("Campaign creation and restoration failed", [cause, restoration]),
                partial=partial,
                uncompensated=(partial,) if partial else (),
            )
            raise AdCPInternalError(internal_detail=fault) from fault
        fault = PartialPlacementFault(cause, partial=partial, compensated=(partial,) if partial else ())
        if isinstance(cause, AdCPSalesAgentError):
            cause.internal_detail = PartialPlacementFault(
                cause.internal_detail or LookupError(plan.media_buy_id),
                partial=partial,
                compensated=(partial,) if partial else (),
            )
            raise
        raise AdCPAdapterError(internal_detail=fault) from fault
    placed = placement(order_id, lines)
    register_vendor_rollback(lambda: undo(int(placed.order_id)))
    return placed


class FlightUpdate(UpdatePlan):
    placed: Placement
    writes: dict[str, dict[str, JsonValue]]


def plan_flight_changes(
    placed: Placement,
    changes: Sequence[PackageChange],
    *,
    flight_path: str,
    active_field: str,
    enabled: JsonValue,
    paused: JsonValue,
    volume_field: str,
    campaign_activation: tuple[str, str, JsonValue],
    campaign_pause_field: str | None = None,
) -> FlightUpdate | PlanRefusal:
    writes: dict[str, dict[str, JsonValue]] = {}
    problems = []
    for change in changes:
        if isinstance(change, Activate):
            path, field, value = campaign_activation
            writes.setdefault(path, {})[field] = value
            continue
        if change.package_id is not None and change.package_id not in placed.line_items:
            problems.append(
                ErrorProblem(code=ErrorCode.PACKAGE_NOT_FOUND, subject_type="package", subject_id=change.package_id)
            )
            continue
        if isinstance(change, (Pause, Cancel)) and change.package_id is None and campaign_pause_field is not None:
            campaign_path = campaign_activation[0]
            serving = paused if isinstance(change, Cancel) or change.paused else enabled
            writes.setdefault(campaign_path, {})[campaign_pause_field] = serving
            continue
        if isinstance(change, (Pause, Cancel)):
            patch = {active_field: paused if isinstance(change, Cancel) or change.paused else enabled}
        elif isinstance(change, Budget):
            patch = {volume_field: change.volume}
        else:
            problems.append(refusal(change.kind, change.package_id))
            continue
        packages = (change.package_id,) if change.package_id is not None else placed.line_items.keys()
        for package in packages:
            for line in placed.line_items[package]:
                writes.setdefault(f"{flight_path}/{line}", {}).update(patch)
    return PlanRefusal(problems=tuple(problems)) if problems else FlightUpdate(placed=placed, writes=writes)


def execute_flight_changes(vendor: VendorHttpClient, plan: FlightUpdate, *, versioned: bool) -> Placement:
    before: dict[str, dict[str, JsonValue]] = {}
    attempted: list[str] = []

    def write(path: str, values: dict[str, JsonValue], current: dict[str, Any]) -> None:
        if versioned:
            vendor.call("PATCH", path, json={**values, "version": current["version"]})
        else:
            vendor.call("PUT", path, json=values)

    def restore() -> None:
        failures = []
        for path in reversed(attempted):
            try:
                current = vendor.call("GET", path).json()
                previous = before[path]
                intended = plan.writes[path]
                if all(current[k] == v for k, v in previous.items()):
                    continue
                delta = {k: v for k, v in previous.items() if current[k] == intended[k] and current[k] != v}
                if delta:
                    try:
                        write(path, delta, current)
                    except (AdCPSalesAgentError, ValueError, KeyError, TypeError):
                        observed = vendor.call("GET", path).json()
                        if any(observed[k] != v for k, v in delta.items()):
                            raise
                if any(current[k] != v and k not in delta for k, v in previous.items()):
                    raise AdCPAdapterError()
            except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as error:
                failures.append(error)
        if failures:
            raise ExceptionGroup("Flight restoration failed", failures)

    try:
        for path, values in plan.writes.items():
            current = vendor.call("GET", path).json()
            previous = {key: current[key] for key in values}
            if values == previous:
                continue
            before[path] = previous
            attempted.append(path)
            write(path, values, current)
    except (AdCPSalesAgentError, ValueError, KeyError, TypeError) as cause:
        try:
            restore()
        except ExceptionGroup as failure:
            fault = PartialPlacementFault(
                ExceptionGroup("Flight update and restoration failed", [cause, failure]),
                partial=plan.placed,
                uncompensated=(plan.placed,),
            )
            raise AdCPInternalError(internal_detail=fault) from fault
        raise
    register_vendor_rollback(restore)
    return plan.placed


class NoCreativeUpload(CreativePlan):
    placed: Placement


def plan_unavailable_traffic(
    placed: Placement, assignments: Sequence[AssignmentToTraffic]
) -> NoCreativeUpload | PlanRefusal:
    if assignments:
        return PlanRefusal(
            problems=tuple(
                ErrorProblem(
                    code=ErrorCode.UNSUPPORTED_FEATURE,
                    field="creatives",
                    subject_type="creative",
                    subject_id=a.creative.creative_id,
                    package_id=a.package_id,
                )
                for a in assignments
            )
        )
    return NoCreativeUpload(placed=placed)
