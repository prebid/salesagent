"""Native GAM update intent and request-spanning restoration (RFC #2529 §3)."""

import logging
from builtins import ExceptionGroup
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from zeep.helpers import serialize_object
from zeep.xsd.valueobjects import CompoundValue

from src.adapters.gam.buy_execution import _action, _held_datetime, _held_start, _lines, _matches, _select
from src.adapters.gam.buy_plan import PACING
from src.adapters.gam.client import GAMClientManager, safe_get
from src.adapters.gam.compensation import restore_and_verify
from src.adapters.gam.pricing_compatibility import SHARE_OF_VOICE_TYPES, LineItemPlan, PricingCompatibility
from src.adapters.gam.utils.error_handler import GAM_CALL_ERRORS, map_gam_exception
from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.core.adapter_transaction import VendorOperationCancelled, register_vendor_rollback, vendor_stop_signal
from src.core.adapter_types import (
    Activate,
    Budget,
    Cancel,
    Flight,
    Pacing,
    PackageChange,
    Pause,
    Placement,
    PlanRefusal,
    Targeting,
    UpdatePlan,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPConfigurationError,
    AdCPGamUpdateError,
    AdCPInternalError,
    AdCPRateLimitError,
)

GAMRecord = dict[str, Any] | CompoundValue

logger = logging.getLogger(__name__)


class GAMUpdatePlan(UpdatePlan):
    placed: Placement
    changes: tuple[PackageChange, ...]
    time_zone: str


def plan_update(
    placed: Placement, changes: Sequence[PackageChange], time_zone: str | None
) -> GAMUpdatePlan | PlanRefusal:
    if time_zone is None:
        return PlanRefusal(problems=(ErrorProblem(code=ErrorCode.CONFIGURATION_ERROR, field="network_time_zone"),))
    problems = []
    for change in changes:
        package_id = None if isinstance(change, Activate) else change.package_id
        if package_id is not None and package_id not in placed.line_items:
            problems.append(ErrorProblem(code=ErrorCode.PACKAGE_NOT_FOUND, field="package_id", package_id=package_id))
        if isinstance(change, Flight) and change.start_time != "asap" and change.end_time <= change.start_time:
            problems.append(ErrorProblem(code=ErrorCode.VALIDATION_ERROR, field="end_time", package_id=package_id))
        if isinstance(change, Targeting):
            # Booked seller predicates are not present on this change. Refuse
            # rather than replacing their conjunction with buyer-only targeting.
            problems.append(
                ErrorProblem(
                    code=ErrorCode.UNSUPPORTED_FEATURE,
                    field="targeting_overlay",
                    subject_type="package",
                    subject_id=change.package_id,
                    package_id=change.package_id,
                )
            )
    if problems:
        return PlanRefusal(problems=tuple(problems))
    return GAMUpdatePlan(placed=placed, changes=tuple(changes), time_zone=time_zone)


def _set(row: GAMRecord, key: str, value: object) -> None:
    row[key] = value


def _read_one(manager: GAMClientManager, placed: Placement, identity: str) -> GAMRecord:
    rows = _select(
        manager,
        "LineItemService",
        "getLineItemsByStatement",
        "id = :id AND orderId = :orderId",
        id=int(identity),
        orderId=int(placed.order_id),
    )
    if len(rows) != 1:
        raise AdCPAdapterError(field="line_item_id")
    return cast(GAMRecord, rows[0])


@contextmanager
def _restoration_details(
    identity: str, before: dict[str, Any], attempted: dict[str, Any], *, kind: str = "line_item"
) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        error.add_note(
            f"GAM restoration {kind}_id={identity}; prior fields={before!r}; expected acknowledged fields={attempted!r}"
        )
        if "primaryGoal" in before:
            error.add_note(
                f"GAM restoration line_item_id={identity}; prior primaryGoal.units={before['primaryGoal']['units']!r}; "
                f"expected acknowledged units={attempted['primaryGoal']['units']!r}"
            )
        logger.exception("GAM restoration failed for %s_id=%s", kind, identity)
        raise


def _restore_fields(
    manager: GAMClientManager, placed: Placement, identity: str, before: dict[str, Any], attempted: dict[str, Any]
) -> None:
    with _restoration_details(identity, before, attempted):
        _restore_vendor_fields(
            lambda: _read_one(manager, placed, identity),
            lambda row: manager.get_service("LineItemService").updateLineItems([row]),
            before,
            attempted,
        )


def _restore_vendor_fields(
    read: Callable[[], GAMRecord],
    write: Callable[[GAMRecord], object],
    before: dict[str, Any],
    attempted: dict[str, Any],
) -> None:
    """Restore only our acknowledged fields, preserving an intervening external edit."""
    row = read()
    changed = False
    for field, old in before.items():
        current = safe_get(row, field)
        if _matches(old, current):
            continue
        if field not in attempted or not _matches(attempted[field], current):
            conflict = AdCPGamUpdateError(field=field)
            conflict.add_note(f"Intervening {field}={current!r}; preserving that value")
            raise conflict
        _set(row, field, deepcopy(old))
        changed = True
    if changed:
        restore_and_verify(
            lambda: write(row),
            read,
            lambda observed: all(_matches(old, safe_get(observed, field)) for field, old in before.items()),
        )


def _write_fields(
    manager: GAMClientManager, placed: Placement, identity: str, fields: dict[str, Any], undo: ExitStack
) -> None:
    row = _read_one(manager, placed, identity)
    readable = {field: value for field, value in fields.items() if field != "startDateTimeType"}
    # GAM resolves write-only IMMEDIATELY intent to an actual startDateTime.
    # The observed instant becomes the guarded undo value, never the token.
    immediate = fields.get("startDateTimeType") == "IMMEDIATELY"
    before = {field: serialize_object(safe_get(row, field)) for field in readable}
    if immediate:
        before["startDateTime"] = serialize_object(safe_get(row, "startDateTime"))
    elif before == readable:
        return
    attempted = deepcopy(readable)
    undo.callback(_restore_fields, manager, placed, identity, before, attempted)
    for field, value in fields.items():
        _set(row, field, deepcopy(value))
    manager.get_service("LineItemService").updateLineItems([row])
    observed = _read_one(manager, placed, identity)
    if immediate:
        attempted["startDateTime"] = serialize_object(safe_get(observed, "startDateTime"))
    if any(not _matches(value, safe_get(observed, field)) for field, value in attempted.items()):
        raise AdCPAdapterError(field="line_item")


def _restore_pause(manager: GAMClientManager, placed: Placement, identity: str, was_paused: bool) -> None:
    with _restoration_details(identity, {"paused": was_paused}, {"paused": not was_paused}):
        row = _read_one(manager, placed, identity)
        current = safe_get(row, "status")
        if (current == "PAUSED") != was_paused:
            if was_paused and current not in {"READY", "DELIVERING"}:
                raise AdCPAdapterError(field="paused")
            restore_and_verify(
                lambda: _action(
                    manager,
                    "LineItemService",
                    "performLineItemAction",
                    "PauseLineItems" if was_paused else "ResumeLineItems",
                    identity,
                    orderId=int(placed.order_id),
                ),
                lambda: _read_one(manager, placed, identity),
                lambda observed: (safe_get(observed, "status") == "PAUSED") == was_paused,
            )


def _pause(manager: GAMClientManager, placed: Placement, identity: str, paused: bool, undo: ExitStack) -> None:
    row = _read_one(manager, placed, identity)
    previous = safe_get(row, "status") == "PAUSED"
    if previous != paused:
        undo.callback(_restore_pause, manager, placed, identity, previous)
        _action(
            manager,
            "LineItemService",
            "performLineItemAction",
            "PauseLineItems" if paused else "ResumeLineItems",
            identity,
            orderId=int(placed.order_id),
        )
        if (safe_get(_read_one(manager, placed, identity), "status") == "PAUSED") != paused:
            raise AdCPAdapterError(field="paused")


def _order(manager: GAMClientManager, placed: Placement) -> GAMRecord:
    rows = _select(
        manager,
        "OrderService",
        "getOrdersByStatement",
        "id = :id AND advertiserId = :advertiserId",
        id=int(placed.order_id),
        advertiserId=int(placed.advertiser_id),
    )
    if len(rows) != 1:
        raise AdCPAdapterError(field="order_id")
    return cast(GAMRecord, rows[0])


def _restore_approval(manager: GAMClientManager, placed: Placement, previous: str) -> None:
    with _restoration_details(placed.order_id, {"status": previous}, {"status": "APPROVED"}, kind="order"):
        current = safe_get(_order(manager, placed), "status")
        if current == previous:
            return
        if current != "APPROVED":
            conflict = AdCPGamUpdateError(field="activation")
            conflict.add_note(f"Intervening order status={current!r}; preserving that value")
            raise conflict
        # Disapproval produces DISAPPROVED, not DRAFT. Readback cannot claim an
        # exact undo when GAM has no action restoring the previous status.
        restore_and_verify(
            lambda: _action(
                manager,
                "OrderService",
                "performOrderAction",
                "DisapproveOrders",
                placed.order_id,
                advertiserId=int(placed.advertiser_id),
            ),
            lambda: _order(manager, placed),
            lambda observed: safe_get(observed, "status") == previous,
        )


def _request_approval(manager: GAMClientManager, placed: Placement) -> Exception | None:
    """Only GAM's explicit pending-forecast response makes an unchanged order retryable."""
    try:
        _action(
            manager,
            "OrderService",
            "performOrderAction",
            "ApproveAndOverbookOrders",
            placed.order_id,
            advertiserId=int(placed.advertiser_id),
        )
    except GAM_CALL_ERRORS as fault:
        if "NO_FORECAST_YET" not in str(fault):
            raise
        return fault
    return None


def _approval_status(manager: GAMClientManager, placed: Placement) -> str:
    """Confirm the approval GAM just processed, retrying only the read on a quota refusal."""
    try:
        order = _order(manager, placed)
    except GAM_CALL_ERRORS as fault:
        if not isinstance(map_gam_exception(fault), AdCPRateLimitError):
            raise
        if vendor_stop_signal().wait(1):
            raise VendorOperationCancelled() from fault
        order = _order(manager, placed)
    return str(safe_get(order, "status"))


def _activate(manager: GAMClientManager, placed: Placement, undo: ExitStack) -> None:
    previous = str(safe_get(_order(manager, placed), "status"))
    serving = {"APPROVED", "PAUSED"}
    if previous in serving:
        return
    undo.callback(_restore_approval, manager, placed, previous)
    stop = vendor_stop_signal()
    for remaining_attempts in reversed(range(40)):
        if stop.is_set():
            raise VendorOperationCancelled()
        fault = _request_approval(manager, placed)
        observed = _approval_status(manager, placed)
        if observed in serving:
            return
        if fault is None or observed != previous or remaining_attempts == 0:
            raise AdCPAdapterError(field="activation", internal_detail=fault) from fault
        if stop.wait(15):
            raise VendorOperationCancelled() from fault


def _restore_archive(
    manager: GAMClientManager, placed: Placement, line_ids: tuple[str, ...], order_changed: bool
) -> None:
    if order_changed:
        _action(
            manager,
            "OrderService",
            "performOrderAction",
            "UnarchiveOrders",
            placed.order_id,
            advertiserId=int(placed.advertiser_id),
        )
        if safe_get(_order(manager, placed), "isArchived"):
            raise AdCPAdapterError(field="rollback")
    for identity in line_ids:
        _action(
            manager,
            "LineItemService",
            "performLineItemAction",
            "UnarchiveLineItems",
            identity,
            orderId=int(placed.order_id),
        )
        if safe_get(_read_one(manager, placed, identity), "isArchived"):
            raise AdCPAdapterError(field="rollback")


def _cancel(manager: GAMClientManager, placed: Placement, package_id: str | None, undo: ExitStack) -> None:
    packages = placed.line_items if package_id is None else (package_id,)
    identities = [identity for package in packages for identity in placed.line_items[package]]
    if package_id is None:
        if {str(safe_get(row, "id")) for row in _lines(manager, placed.order_id)} != set(identities):
            raise AdCPAdapterError(field="line_items")
    changed = tuple(
        identity for identity in identities if not safe_get(_read_one(manager, placed, identity), "isArchived")
    )
    order_changed = package_id is None and not safe_get(_order(manager, placed), "isArchived")
    undo.callback(_restore_archive, manager, placed, changed, order_changed)
    for identity in changed:
        _action(
            manager,
            "LineItemService",
            "performLineItemAction",
            "ArchiveLineItems",
            identity,
            orderId=int(placed.order_id),
        )
        if not safe_get(_read_one(manager, placed, identity), "isArchived"):
            raise AdCPAdapterError(field="cancel")
    if order_changed:
        _action(
            manager,
            "OrderService",
            "performOrderAction",
            "ArchiveOrders",
            placed.order_id,
            advertiserId=int(placed.advertiser_id),
        )
        if not safe_get(_order(manager, placed), "isArchived"):
            raise AdCPAdapterError(field="cancel")


def _fields(plan: GAMUpdatePlan, change: PackageChange, row: GAMRecord, now: datetime) -> dict[str, Any]:
    if isinstance(change, Budget):
        goal = serialize_object(safe_get(row, "primaryGoal"))
        # Match the booking planner's interpretation of the core-owned volume,
        # including DAILY, NONE and percentage goals; never derive volume twice.
        line_type = safe_get(row, "lineItemType")
        flight_days = 1
        if goal["goalType"] == "DAILY" and line_type not in SHARE_OF_VOICE_TYPES:
            start = _held_start(row).astimezone(UTC)
            end = _held_datetime(safe_get(row, "endDateTime"), "endDateTime").astimezone(UTC)
            days, remainder = divmod(end - start, timedelta(days=1))
            flight_days = max(1, days + bool(remainder))
        selected = LineItemPlan(line_type, safe_get(row, "priority"), goal["goalType"], goal["unitType"])
        goal["units"] = PricingCompatibility.goal_units(selected, lifetime_units=change.volume, flight_days=flight_days)
        return {"primaryGoal": goal}
    if isinstance(change, Flight):
        fields: dict[str, Any] = {"endDateTime": format_datetime_for_gam(change.end_time, plan.time_zone)}
        if change.start_time == "asap" or change.start_time <= now:
            fields["startDateTimeType"] = "IMMEDIATELY"
        else:
            fields["startDateTimeType"] = "USE_START_DATE_TIME"
            fields["startDateTime"] = format_datetime_for_gam(change.start_time, plan.time_zone)
        return fields
    if isinstance(change, Pacing):
        return {"deliveryRateType": PACING[change.pacing.value]}
    raise AdCPConfigurationError(field="change")


def _apply_change(plan: GAMUpdatePlan, manager: GAMClientManager, change: PackageChange, undo: ExitStack) -> None:
    if isinstance(change, Activate):
        _activate(manager, plan.placed, undo)
        return
    if isinstance(change, Cancel):
        _cancel(manager, plan.placed, change.package_id, undo)
        return
    if isinstance(change, Targeting):
        raise AdCPConfigurationError(field="plan")
    package_ids = plan.placed.line_items if change.package_id is None else (change.package_id,)
    for package_id in package_ids:
        for identity in plan.placed.line_items[package_id]:
            if isinstance(change, Pause):
                _pause(manager, plan.placed, identity, change.paused, undo)
            else:
                fields = _fields(plan, change, _read_one(manager, plan.placed, identity), datetime.now(UTC))
                _write_fields(manager, plan.placed, identity, fields, undo)


def execute_update(plan: GAMUpdatePlan, manager: GAMClientManager) -> Placement:
    undo = ExitStack()
    failed_restoration: ExceptionGroup | None = None
    try:
        try:
            _order(manager, plan.placed)
            for change in plan.changes:
                _apply_change(plan, manager, change, undo)
        except GAM_CALL_ERRORS as original:
            classified = map_gam_exception(original)
            if isinstance(classified, AdCPRateLimitError):
                raise classified from original
            raise AdCPGamUpdateError(internal_detail=original) from original
    except Exception as original:
        try:
            undo.close()
        except Exception as restoration:
            failed_restoration = ExceptionGroup("GAM update restoration failed", [original, restoration])
        if failed_restoration is None:
            raise
    if failed_restoration is not None:
        raise AdCPInternalError(internal_detail=failed_restoration) from failed_restoration.exceptions[0]
    register_vendor_rollback(undo.pop_all().close)
    return plan.placed
