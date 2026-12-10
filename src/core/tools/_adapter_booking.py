"""Plan bookings per connection, record their placements and compensate a partial buy."""

from __future__ import annotations

import asyncio
from builtins import BaseExceptionGroup
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from adcp.types.domains.enums.pacing import Pacing

from src.core.adapter_transaction import vendor_commit_scope, vendor_rollback_scope
from src.core.adapter_types import (
    Activate,
    ActivationPending,
    BuyToPlace,
    Cancel,
    PackagePricing,
    PackageToPlace,
    PartialPlacementFault,
    Placement,
    Plan,
    PlanRefusal,
    ProductConfig,
)
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError, AdCPInternalError, AdCPPersistedStateError, AdCPSalesAgentError
from src.core.format_resolver import snapshot_adapter_format_ids
from src.core.idempotency_canonical import canonical_payload_hash, canonical_plan_hash
from src.core.schemas import Targeting
from src.core.tools._adapter_audit import adapter_execution_receipt, adapter_update_details
from src.core.tools._creative_trafficking import (
    CarrierKey,
    _adapter_refusal,
    _carriers_by_package_id,
    _with_html5_bundles,
)

if TYPE_CHECKING:
    from src.adapters.base import AdapterCreateRequest, AdServerAdapter
    from src.core.creative_assignment_inputs import PackageCreativeInputs
    from src.core.database.repositories.placement import PlacementRepository
    from src.core.resolved_identity import ResolvedIdentity
    from src.core.schemas import MediaPackage
    from src.core.traffic_carrier import CreativeToTraffic


def package_to_place(
    package: MediaPackage,
    *,
    product_id: str,
    product_config: ProductConfig,
    pricing: PackagePricing,
    budget: Decimal,
    pacing: Pacing | None,
    creatives: tuple[CreativeToTraffic, ...],
) -> PackageToPlace[ProductConfig]:
    """Carry the selected price, booked format snapshots and actual trafficking inputs together."""
    return PackageToPlace[ProductConfig](
        package_id=package.package_id,
        product_id=product_id,
        name=package.name,
        delivery_type=package.delivery_type,
        product_config=product_config,
        pricing=pricing,
        budget=budget,
        unit_cost=Decimal(str(package.cpm)),
        volume=package.impressions,
        pacing=pacing,
        paused=package.paused,
        formats_to_provide=tuple(package.formats_to_provide or ()),
        format_ids=(
            snapshot_adapter_format_ids(package.formats_to_provide)
            if package.formats_to_provide
            else tuple(package.format_ids)
        ),
        targeting_overlay=Targeting.model_validate(package.targeting_overlay, from_attributes=True)
        if package.targeting_overlay is not None
        else None,
        creatives=creatives,
    )


def _booking_advertiser_id(identity: ResolvedIdentity, adapter_key: str) -> str:
    """The selected advertiser, using the account when simulation needs no vendor mapping."""
    advertiser = (
        identity.account.account_id
        if identity.in_sandbox and identity.account is not None
        else identity.principal.get_adapter_id(adapter_key)
    )
    if not advertiser or not advertiser.strip():
        raise AdCPConfigurationError(field="advertiser_id")
    return advertiser


async def plan_bookings(
    media_buy_id: str,
    request: AdapterCreateRequest,
    identity: ResolvedIdentity,
    packages: Sequence[MediaPackage],
    *,
    owners_by_package: Mapping[str, str],
    adapters: Mapping[str, AdServerAdapter],
    adapter_types: Mapping[str, str],
    product_inputs: Mapping[str, ProductConfig],
    package_pricing: Mapping[str, dict[str, Any]],
    pacing: Mapping[str, Pacing | str | None],
    carriers: dict[CarrierKey, CreativeToTraffic],
    start_time: datetime | Literal["asap"],
    end_time: datetime,
    currency: str,
) -> dict[str, Plan]:
    """Build and validate every selected connection's plan from caller-read package facts."""

    for connection_id, executor in adapters.items():
        owned = {key: value for key, value in carriers.items() if owners_by_package[key[0]] == connection_id}
        carriers.update(await _with_html5_bundles(executor, owned, packages))
    by_package = _carriers_by_package_id(packages, carriers)
    to_place = []
    for package in packages:
        product_id = package.product_id
        if not product_id:
            raise AdCPPersistedStateError(
                field="product_id", details=ConfigurationDetails(package_id=package.package_id)
            )
        owner = owners_by_package[package.package_id]
        terms = package_pricing[package.package_id]
        package_pacing = pacing.get(package.package_id)
        to_place.append(
            (
                owner,
                package_to_place(
                    package,
                    product_id=product_id,
                    product_config=product_inputs[product_id],
                    pricing=PackagePricing(option=terms["selected_option"], bid_price=terms.get("bid_price")),
                    budget=Decimal(str(request.total_budget if package.budget is None else package.budget)),
                    pacing=Pacing(package_pacing) if package_pacing is not None else None,
                    creatives=by_package[package.package_id],
                ),
            )
        )
    groups: dict[str, list[PackageToPlace[ProductConfig]]] = {}
    for owner, selected in to_place:
        groups.setdefault(owner, []).append(selected)
    plans = {}
    for connection_id, group in sorted(groups.items()):
        buy = BuyToPlace[ProductConfig](
            media_buy_id=media_buy_id,
            connection_id=connection_id,
            advertiser_id=_booking_advertiser_id(identity, adapter_types[connection_id]),
            brand=request.brand,
            po_number=request.po_number,
            currency=currency,
            total_budget=sum((selected.budget for selected in group), Decimal(0)),
            start_time="asap" if start_time == "asap" else start_time.astimezone(UTC),
            end_time=end_time.astimezone(UTC),
            packages=tuple(group),
        )
        plans[buy.connection_id] = plan_booking(adapters[buy.connection_id], buy, packages)
    return plans


def plan_booking(adapter: AdServerAdapter, buy: BuyToPlace, packages: Sequence[MediaPackage] = ()) -> Plan:
    """The booking entry point for a single resolved owner and its packages."""
    plan = adapter.plan(buy)
    if isinstance(plan, PlanRefusal):
        raise _adapter_refusal(plan.problems, packages)
    return plan


def booking_plan_hash(plans: Mapping[str, Plan], assignments: Mapping[str, PackageCreativeInputs]) -> str:
    """Bind the owner and every reviewed placement/weight to the adapter's executable plan."""
    terms = [
        [
            package_id,
            [[canonical_plan_hash(term) for term in sorted(group, key=lambda a: a.creative_id)] for group in sources],
        ]
        for package_id, sources in sorted(assignments.items())
    ]
    return canonical_payload_hash(
        {"plans": [[owner, plan.content_hash] for owner, plan in sorted(plans.items())], "assignments": terms}
    )


async def activate_placements(
    placements: Sequence[Placement],
    adapters: Mapping[str, AdServerAdapter],
    packages: Sequence[MediaPackage] = (),
    *,
    wait_for_activation: bool = False,
) -> None:
    """Preflight every activation, then retry only the placement that is still preparing."""
    plans = []
    for placed in placements:
        executor = adapters[placed.connection_id]
        plan = executor.plan_update(placed, (Activate(),))
        if isinstance(plan, PlanRefusal):
            raise _adapter_refusal(plan.problems, packages)
        plans.append((executor, plan))
    attempts = 40 if wait_for_activation else 1
    for executor, plan in plans:
        for attempt in range(attempts):
            try:
                executor.execute_update(plan)
                break
            except ActivationPending:
                if attempt + 1 == attempts:
                    raise
                await asyncio.sleep(15)


class _ConnectionBookingFault(PartialPlacementFault):
    """Exact whole-booking cancellation evidence, distinct from executor undo."""


def _cancel_booked_connections(
    adapters: Mapping[str, AdServerAdapter],
    accepted: Sequence[Placement],
    identity: ResolvedIdentity,
) -> tuple[list[Placement], list[Placement], list[Exception]]:
    cancelled: list[Placement] = []
    outstanding: list[Placement] = []
    failures: list[Exception] = []
    changes = (Cancel(),)
    for placed in reversed(accepted):
        try:
            executor = adapters[placed.connection_id]
            plan = executor.plan_update(placed, changes)
            if isinstance(plan, PlanRefusal):
                raise _adapter_refusal(plan.problems, ())
            with adapter_execution_receipt(
                identity,
                connection_id=placed.connection_id,
                media_buy_id=placed.media_buy_id,
                operation="execute_update",
                details={**adapter_update_details(changes), "order_id": placed.order_id},
            ):
                released = executor.execute_update(plan)
                if (
                    released.connection_id,
                    released.media_buy_id,
                    released.advertiser_id,
                    released.order_id,
                    released.line_items,
                ) != (
                    placed.connection_id,
                    placed.media_buy_id,
                    placed.advertiser_id,
                    placed.order_id,
                    placed.line_items,
                ):
                    raise AdCPPersistedStateError(field="placement")
        except Exception as fault:
            failures.append(fault)
            outstanding.append(placed)
        else:
            cancelled.append(placed)
    return cancelled, outstanding, failures


def _booking_failure(
    original: Exception,
    accepted: Sequence[Placement],
    cancelled: Sequence[Placement],
    outstanding: Sequence[Placement],
    failures: Sequence[Exception],
) -> _ConnectionBookingFault:
    causes: list[BaseException] = []
    previous = (
        (original.__cause__, original.internal_detail) if isinstance(original, AdCPSalesAgentError) else (original,)
    )
    for cause in (*previous, *failures):
        if cause is not None and all(cause is not seen for seen in causes):
            causes.append(cause)
    detail = (
        BaseExceptionGroup("Cross-connection booking compensation", causes)
        if len(causes) > 1
        else (causes[0] if causes else None)
    )
    return _ConnectionBookingFault(
        detail,
        partial=accepted[-1],
        compensated=tuple(cancelled),
        uncompensated=tuple(outstanding),
    )


def execute_bookings(
    repository: PlacementRepository,
    adapters: Mapping[str, AdServerAdapter],
    plans: Mapping[str, Plan],
    accepted: list[Placement],
    *,
    identity: ResolvedIdentity,
    media_buy_id: str,
    package_owners: Mapping[str, str],
) -> None:
    """Book every owner; a later executor refusal cancels earlier owners newest first."""
    with vendor_commit_scope(repository.after_commit), vendor_rollback_scope() as discard_booking_undo:
        for owner, plan in sorted(plans.items()):
            expected = {package_id for package_id, selected in package_owners.items() if selected == owner}
            failure: Exception | None = None
            try:
                with adapter_execution_receipt(
                    identity,
                    connection_id=owner,
                    media_buy_id=media_buy_id,
                    operation="execute",
                    details={"plan_hash": plan.content_hash, "package_ids": sorted(expected)},
                ):
                    placed = adapters[owner].execute(plan)
            except Exception as original:
                if not accepted:
                    raise
                failure = original
            if failure is not None:
                cancelled, outstanding, failures = _cancel_booked_connections(adapters, accepted, identity)
                # Public cancellation must survive the outer seller rollback. Its
                # inverse callbacks and the superseded booking callbacks are not due.
                discard_booking_undo()
                fault = _booking_failure(failure, accepted, cancelled, outstanding, failures)
                if isinstance(failure, AdCPSalesAgentError):
                    raise failure from fault
                raise fault
            accepted.append(placed)
            if placed.connection_id != owner or placed.media_buy_id != media_buy_id:
                raise AdCPPersistedStateError(field="placement")
            if set(placed.line_items) != expected:
                raise AdCPPersistedStateError(field="line_items")
            repository.save(placed)


def retain_unreleased_placements(repository: PlacementRepository, outstanding: Sequence[Placement]) -> None:
    """Keep known vendor survivors without choosing among conflicting order identities."""
    orders: dict[str, set[str]] = {}
    for placed in outstanding:
        orders.setdefault(placed.connection_id, set()).add(placed.order_id)
    for placed in outstanding:
        # The placement key can hold one order per connection. Conflicting
        # identities remain in the full workflow evidence; never pick one.
        if len(orders[placed.connection_id]) == 1:
            repository.save(placed)


def _booking_causes(error: BaseException) -> Iterator[BaseException]:
    """Visit each vendor fault, including grouped restoration failures, once."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        cause = pending.pop()
        if id(cause) in seen:
            continue
        seen.add(id(cause))
        yield cause
        if isinstance(cause, BaseExceptionGroup):
            pending.extend(cause.exceptions)
        if isinstance(cause, AdCPSalesAgentError) and cause.internal_detail is not None:
            pending.append(cause.internal_detail)
        if cause.__cause__ is not None:
            pending.append(cause.__cause__)


def uncertain_placements(error: BaseException, accepted: Sequence[Placement] = ()) -> tuple[bool, list[Placement]]:
    """Retain the executor's reconciliation evidence, even when a write and its undo both failed."""
    uncertain = False
    precise_connection_result = False
    unlocated_rollback_failure = False
    outstanding: list[Placement] = []
    for cause in _booking_causes(error):
        if isinstance(cause, _ConnectionBookingFault):
            precise_connection_result = True
        if isinstance(cause, PartialPlacementFault):
            uncertain |= bool(cause.uncompensated) or cause.partial is None
            outstanding.extend(cause.uncompensated)
        if isinstance(cause, AdCPInternalError) and isinstance(cause.internal_detail, BaseExceptionGroup):
            unlocated_rollback_failure = True
    if unlocated_rollback_failure:
        uncertain = True
        if not precise_connection_result:
            outstanding.extend(accepted)
    return uncertain, list({(p.connection_id, p.order_id): p for p in outstanding}.values())
