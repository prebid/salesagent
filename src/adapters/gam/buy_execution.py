"""Sequential native booking under the caller's durable connection/buy lease.

This component neither acquires that lease nor activates the routed booking path.
Core must keep it through reconciliation, writes and Placement persistence. Reads
are a census, not a CREATE atomicity or bounded-visibility assumption: uncertain
partial state stops execution and is never blindly replayed.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from src.adapters.gam.buy_plan import GAMBuyPlan, GAMLineItemSpec, materialize_line_item
from src.adapters.gam.client import GAMClientManager, safe_get
from src.adapters.gam.utils.naming import truncate_name_with_suffix
from src.adapters.gam_implementation_config_schema import NamedCustomTargetingValue
from src.core.adapter_transaction import register_vendor_rollback
from src.core.adapter_types import PartialPlacementFault, Placement
from src.core.exceptions import AdCPAdapterError, AdCPConflictError
from src.core.traffic_carrier import TrafficSize
from src.core.utils import naming
from src.services.ai.config import SellerAIConfig

logger = logging.getLogger(__name__)


def _select(manager: GAMClientManager, service: str, operation: str, where: str, **bindings: str | int) -> list[object]:
    """One bound, fully paged SDK query; never turn a failed read into absence."""
    builder = manager.get_statement_builder().Where(where).OrderBy("id", ascending=True).Limit(500)
    for key, value in bindings.items():
        builder.WithBindVariable(key, value)
    rows: list[object] = []
    offset = 0
    while True:
        page = getattr(manager.get_service(service), operation)(builder.Offset(offset).ToStatement())
        batch = safe_get(page, "results") or []
        total = safe_get(page, "totalResultSetSize")
        if not batch:
            if total is not None and offset < int(total):
                raise AdCPAdapterError(field="page")
            return rows
        if total is None:
            raise AdCPAdapterError(field="totalResultSetSize")
        rows.extend(batch)
        offset += len(batch)
        if offset >= int(total):
            return rows


def _orders(manager: GAMClientManager, plan: GAMBuyPlan) -> list[object]:
    rows = _select(
        manager,
        "OrderService",
        "getOrdersByStatement",
        "name LIKE :name AND advertiserId = :advertiserId",
        name=f"%{plan.ownership_tag}",
        advertiserId=int(plan.advertiser_id),
    )
    # LIKE may over-select when an encoded ID contains a wildcard. Ownership is exact.
    return [row for row in rows if isinstance(name := safe_get(row, "name"), str) and name.endswith(plan.ownership_tag)]


def _lines(manager: GAMClientManager, order_id: str) -> list[object]:
    return _select(manager, "LineItemService", "getLineItemsByStatement", "orderId = :orderId", orderId=int(order_id))


def _id(row: object) -> str:
    value = safe_get(row, "id")
    try:
        if int(value) > 0:
            return str(int(value))
    except (ValueError, TypeError):
        pass
    raise AdCPAdapterError(field="id")


def _held_value(row: object, key: str) -> object:
    value: object = safe_get(row, key)
    if key == "xsi_type" and value is None:
        # googleads consumes this writer hint; Zeep retains the schema QName.
        value = safe_get(safe_get(safe_get(row, "_xsd_type"), "qname"), "localname")
    return value


def _matches(expected: object, held: object) -> bool:
    """Project only authored fields; unordered SOAP collections retain multiplicity."""
    if isinstance(expected, Mapping):
        for key, value in expected.items():
            actual = _held_value(held, key)
            if key == "creativePlaceholders":
                # Named and general slots may have the same size. GAM can reorder
                # them; an unnamed slot must match an unnamed slot on readback.
                value = [{"targetingName": None} | slot for slot in value]
            if not _matches(value, actual):
                return False
        return True
    if isinstance(expected, list):
        return _matches_collection(expected, held)
    return expected == held


def _matches_collection(expected: list, held: object) -> bool:
    # Quadratic multiset matching preserves duplicate SOAP values. Large
    # targeting lists should move to a projection keyed by their schema.
    if held is None:
        remaining = []
    elif isinstance(held, Sequence) and not isinstance(held, (str, bytes)):
        remaining = list(held)
    else:
        return False
    for value in expected:
        for index, candidate in enumerate(remaining):
            if _matches(value, candidate):
                remaining.pop(index)
                break
        else:
            return False
    return not remaining


def _checked_order(plan: GAMBuyPlan, rows: Sequence[object]) -> object:
    if len(rows) != 1:
        raise AdCPConflictError(field="order")
    order = rows[0]
    expected = {key: value for key, value in plan.order.items() if key != "name"}
    held_name = safe_get(order, "name")
    if (
        not _matches({**expected, "advertiserId": int(plan.advertiser_id)}, order)
        or not isinstance(held_name, str)
        or not held_name.endswith(plan.ownership_tag)
        or safe_get(order, "isArchived", False)
    ):
        raise AdCPConflictError(field="order")
    _id(order)
    return order


def _placement(plan: GAMBuyPlan, order_id: str, rows: Sequence[object], *, verified: bool = False) -> Placement:
    by_package = {
        spec.package_id: tuple(
            dict.fromkeys(
                _id(row)
                for row in rows
                if safe_get(row, "externalId") == spec.package_id and str(safe_get(row, "orderId")) == order_id
            )
        )
        for spec in plan.line_items
    }
    sizes = (
        {
            _id(row): tuple(
                TrafficSize(
                    width=safe_get(safe_get(slot, "size"), "width"), height=safe_get(safe_get(slot, "size"), "height")
                )
                for slot in safe_get(row, "creativePlaceholders")
            )
            for row in rows
        }
        if verified
        else None
    )
    return Placement(
        connection_id=plan.connection_id,
        media_buy_id=plan.media_buy_id,
        advertiser_id=plan.advertiser_id,
        order_id=order_id,
        line_items={key: ids for key, ids in by_package.items() if ids},
        line_item_creative_sizes=sizes,
    )


def _held_datetime(value: object, field: str) -> datetime:
    date = safe_get(value, "date")
    try:
        return datetime(
            int(safe_get(date, "year")),
            int(safe_get(date, "month")),
            int(safe_get(date, "day")),
            int(safe_get(value, "hour")),
            int(safe_get(value, "minute")),
            int(safe_get(value, "second")),
            tzinfo=ZoneInfo(safe_get(value, "timeZoneId")),
        )
    except (TypeError, ValueError, KeyError) as error:
        raise AdCPAdapterError(field=field, internal_detail=error) from error


def _held_start(row: object) -> datetime:
    return _held_datetime(safe_get(row, "startDateTime"), "startDateTime")


def _compatible(spec: GAMLineItemSpec, row: object, order_id: str) -> bool:
    # The first execution's held start is evidence for deferred CPD/ASAP arithmetic.
    # A retry never advances an existing booking to the retry's clock.
    start = _held_start(row)
    # GAM DateTime holds whole seconds, including the authored future start.
    if not isinstance(spec.flight.start_time, str) and start < spec.flight.start_time.replace(microsecond=0):
        return False
    expected = materialize_line_item(spec, order_id=order_id, now=start)
    expected.pop("startDateTimeType", None)  # Write-only intent; GAM holds the resolved start.
    return not safe_get(row, "isArchived", False) and _matches(expected, row)


def _verified_placement(plan: GAMBuyPlan, order_id: str, rows: Sequence[object]) -> Placement:
    expected = {spec.package_id: spec for spec in plan.line_items}
    ids = [_id(row) for row in rows]
    keys = [safe_get(row, "externalId") for row in rows]
    if len(ids) != len(set(ids)) or len(keys) != len(expected) or set(keys) != set(expected):
        raise AdCPAdapterError(field="line_items")
    if not all(_compatible(expected[safe_get(row, "externalId")], row, order_id) for row in rows):
        raise AdCPAdapterError(field="line_items")
    return _placement(plan, order_id, rows, verified=True)


def _action(manager: GAMClientManager, service: str, operation: str, action: str, identity: str, **scope: int) -> None:
    builder = manager.get_statement_builder().Where("id = :id" + "".join(f" AND {key} = :{key}" for key in scope))
    for key, value in {"id": int(identity), **scope}.items():
        builder.WithBindVariable(key, value)
    statement = builder.ToStatement()
    getattr(manager.get_service(service), operation)({"xsi_type": action}, statement)


def _compensate(manager: GAMClientManager, plan: GAMBuyPlan, partial: Placement, rows: Sequence[object]) -> bool:
    """Only a positively acknowledged new order enters here. Verify children first.

    Action acknowledgments (including zero changes or lost replies) prove nothing;
    actual archived readback proves each effect. Never assume a parent cascade.
    """
    try:
        expected = {spec.package_id for spec in plan.line_items}
        if any(
            str(safe_get(row, "orderId")) != partial.order_id or safe_get(row, "externalId") not in expected
            for row in rows
        ):
            return False
        for row in rows:
            try:
                _action(
                    manager,
                    "LineItemService",
                    "performLineItemAction",
                    "ArchiveLineItems",
                    _id(row),
                    orderId=int(partial.order_id),
                )
            except Exception:
                logger.warning("GAM child archive reply failed; checking held state", exc_info=True)
        children = _lines(manager, partial.order_id)
        if {_id(row) for row in children} != {_id(row) for row in rows} or not all(
            safe_get(row, "isArchived", False) for row in children
        ):
            return False
        try:
            _action(
                manager,
                "OrderService",
                "performOrderAction",
                "ArchiveOrders",
                partial.order_id,
                advertiserId=int(plan.advertiser_id),
            )
        except Exception:
            logger.warning("GAM order archive reply failed; checking held state", exc_info=True)
        orders = _orders(manager, plan)
        return (
            len(orders) == 1 and _id(orders[0]) == partial.order_id and bool(safe_get(orders[0], "isArchived", False))
        )
    except Exception:
        logger.warning("GAM compensation could not be established", exc_info=True)
        return False


def _line_keys(rows: Sequence[object]) -> set[tuple[str, str, str]]:
    return {(str(safe_get(row, "orderId")), str(safe_get(row, "externalId")), _id(row)) for row in rows}


def _failed(
    cause: BaseException,
    manager: GAMClientManager,
    plan: GAMBuyPlan,
    order_id: str,
    rows: Sequence[object],
    *,
    owned: bool,
    known: Sequence[object] = (),
) -> PartialPlacementFault:
    partial = _placement(plan, order_id, (*rows, *known))
    # Conflicting census/acknowledgment evidence cannot authorize cleanup. Keep
    # all scoped identities unresolved until every known object is observed.
    compensated = owned and _line_keys(known) <= _line_keys(rows) and _compensate(manager, plan, partial, rows)
    return PartialPlacementFault(
        cause,
        partial=partial,
        compensated=(partial,) if compensated else (),
        uncompensated=() if compensated else (partial,),
    )


def _completed(plan: GAMBuyPlan, order_id: str, rows: Sequence[object]) -> Placement:
    placed = _verified_placement(plan, order_id, rows)
    paused = {spec.package_id: spec.paused for spec in plan.line_items}
    if any((safe_get(row, "status") == "PAUSED") != paused[safe_get(row, "externalId")] for row in rows):
        raise AdCPAdapterError(field="paused")
    return placed


def _acknowledged_lines(plan: GAMBuyPlan, order_id: str, reply: Sequence[object] | None) -> list[object]:
    """Retain only scoped known identities; acknowledgments are never completion proof."""
    packages = {spec.package_id for spec in plan.line_items}
    by_id: dict[str, list[object]] = {}
    for row in reply or ():
        if str(safe_get(row, "orderId")) != order_id or safe_get(row, "externalId") not in packages:
            continue
        try:
            identity = _id(row)
        except AdCPAdapterError:
            continue
        by_id.setdefault(identity, []).append(row)
    return [rows[0] for rows in by_id.values() if len({safe_get(row, "externalId") for row in rows}) == 1]


def _read_lines(
    manager: GAMClientManager,
    plan: GAMBuyPlan,
    order_id: str,
    *,
    known: Sequence[object] = (),
    prior_fault: Exception | None = None,
) -> list[object]:
    try:
        return _lines(manager, order_id)
    except Exception as cause:
        original = prior_fault or cause
        raise _failed(original, manager, plan, order_id, (), owned=False, known=known) from original


def _new_order(plan: GAMBuyPlan, manager: GAMClientManager) -> tuple[str, bool, str]:
    acknowledged = None
    failure: Exception | None = None
    try:
        acknowledged = manager.get_service("OrderService").createOrders(
            [{**copy.deepcopy(plan.order), "advertiserId": int(plan.advertiser_id)}]
        )
    except Exception as cause:
        failure = cause
    known_id = None
    if acknowledged:
        try:
            known_id = _id(_checked_order(plan, acknowledged))
        except Exception:
            logger.warning("GAM order acknowledgment is invalid; reconciling held state", exc_info=True)
    try:
        held = _checked_order(plan, _orders(manager, plan))
        order_id = _id(held)
    except Exception as cause:
        original = failure or cause
        if known_id is not None:
            raise _failed(original, manager, plan, known_id, (), owned=False) from original
        raise PartialPlacementFault(original) from original
    if known_id is not None and known_id != order_id:
        conflict = AdCPConflictError(field="order")
        acknowledged_placement = _placement(plan, known_id, ())
        observed_placement = _placement(plan, order_id, ())
        raise PartialPlacementFault(
            conflict,
            partial=acknowledged_placement,
            uncompensated=(acknowledged_placement, observed_placement),
        ) from conflict
    return order_id, known_id == order_id, str(safe_get(held, "name"))


def _pause_packages(
    plan: GAMBuyPlan, manager: GAMClientManager, placed: Placement, rows: Sequence[object]
) -> Placement:
    paused_ids = {placed.line_items[spec.package_id][0] for spec in plan.line_items if spec.paused}
    failure: Exception | None = None
    for identity in paused_ids:
        try:
            _action(
                manager,
                "LineItemService",
                "performLineItemAction",
                "PauseLineItems",
                identity,
                orderId=int(placed.order_id),
            )
        except Exception as cause:
            failure = cause
    if paused_ids:
        rows = _read_lines(manager, plan, placed.order_id, known=rows, prior_fault=failure)
    try:
        return _completed(plan, placed.order_id, rows)
    except Exception as cause:
        if failure is not None:
            raise failure from cause
        raise


def _create_lines(
    plan: GAMBuyPlan, manager: GAMClientManager, order_id: str, payloads: list[dict[str, object]], *, owned: bool
) -> Placement:
    acknowledged = None
    failure: Exception | None = None
    try:
        acknowledged = manager.get_service("LineItemService").createLineItems(payloads)
    except Exception as cause:
        failure = cause
    known = _acknowledged_lines(plan, order_id, acknowledged)
    rows = _read_lines(manager, plan, order_id, known=known, prior_fault=failure)
    try:
        placed = _verified_placement(plan, order_id, rows)
        if not _line_keys(known) <= _line_keys(rows):
            raise AdCPAdapterError(field="line_items")
    except Exception as cause:
        original = failure or cause
        raise _failed(original, manager, plan, order_id, rows, owned=owned, known=known) from original
    try:
        return _pause_packages(plan, manager, placed, rows)
    except PartialPlacementFault:
        raise  # A failed census remains unresolved; never clean up from acknowledgments.
    except Exception as cause:
        raise _failed(cause, manager, plan, order_id, rows, owned=owned) from cause


def _resolved_plan(plan: GAMBuyPlan, resolve_value: Callable[[str, str], int]) -> GAMBuyPlan:
    """Resolve only the named values the approved pure plan carries, once per key/name."""
    resolved: dict[NamedCustomTargetingValue, int] = {}

    def resolve(value: object) -> object:
        if isinstance(value, NamedCustomTargetingValue):
            if value not in resolved:
                resolved[value] = resolve_value(str(value.key_id), value.name)
            return resolved[value]
        if isinstance(value, dict):
            return {key: resolve(child) for key, child in value.items()}
        if isinstance(value, list):
            # Names and explicit IDs can resolve to the same GAM value. GAM takes each once.
            children = [resolve(child) for child in value]
            return list(dict.fromkeys(children)) if all(isinstance(child, int) for child in children) else children
        return value

    return plan.model_copy(
        update={
            "line_items": tuple(
                spec.model_copy(update={"line_item": resolve(spec.line_item)}) for spec in plan.line_items
            )
        }
    )


def _named_plan(plan: GAMBuyPlan, held_name: str) -> GAMBuyPlan:
    specs = tuple(
        spec.model_copy(
            update={
                "line_item": {
                    **spec.line_item,
                    "name": truncate_name_with_suffix(
                        naming.apply_naming_template(
                            spec.line_name_template, {**spec.line_name_context, "order_name": held_name}
                        ),
                        255,
                    ),
                }
            }
        )
        for spec in plan.line_items
    )
    return plan.model_copy(update={"order": {**plan.order, "name": held_name}, "line_items": specs})


def execute_gam_buy(
    plan: GAMBuyPlan,
    manager: GAMClientManager,
    *,
    now: datetime,
    resolve_value: Callable[[str, str], int],
    tenant_ai_config: SellerAIConfig,
) -> Placement:
    """Execute once under the caller-held lease; reconcile instead of replaying writes."""
    plan = _resolved_plan(plan, resolve_value)
    existing = _orders(manager, plan)
    if existing:
        held = _checked_order(plan, existing)
        order_id = _id(held)
        plan = _named_plan(plan, str(safe_get(held, "name")))
        rows = _read_lines(manager, plan, order_id)
        try:
            return _completed(plan, order_id, rows)
        except Exception as cause:
            raise _failed(cause, manager, plan, order_id, rows, owned=False) from cause
    return _execute_new_buy(plan, manager, now, tenant_ai_config)


def _execute_new_buy(
    plan: GAMBuyPlan, manager: GAMClientManager, now: datetime, tenant_ai_config: SellerAIConfig
) -> Placement:
    # Materialize the WHOLE approved plan before its first mutation, including
    # expired-flight failures. The temporary ID is replaced only after CREATE.
    payloads = [materialize_line_item(spec, order_id="0", now=now) for spec in plan.line_items]
    rendered = plan.naming.render(tenant_ai_config, now)
    plan = _named_plan(plan, truncate_name_with_suffix(f"{rendered} {plan.ownership_tag}", 255))
    order_id, owned, held_name = _new_order(plan, manager)
    plan = _named_plan(plan, held_name)
    for payload, spec in zip(payloads, plan.line_items, strict=True):
        payload.update(name=spec.line_item["name"], orderId=int(order_id))
    before = _read_lines(manager, plan, order_id)
    if before:
        incomplete = AdCPAdapterError(field="line_items")
        raise _failed(incomplete, manager, plan, order_id, before, owned=False) from incomplete
    placed = _create_lines(plan, manager, order_id, payloads, owned=owned)
    if owned:

        def undo() -> None:
            rows = _lines(manager, placed.order_id)
            if not _compensate(manager, plan, placed, rows):
                raise PartialPlacementFault(AdCPAdapterError(field="rollback"), partial=placed, uncompensated=(placed,))

        register_vendor_rollback(undo)
    return placed
