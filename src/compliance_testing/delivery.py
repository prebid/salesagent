"""``simulate_delivery``: the delivery the mock ad server reports for a media buy.

Spec: comply-test-controller.mdx § simulate_delivery ("Subsequent calls to
``get_media_buy_delivery`` MUST reflect this data. Delivery simulation is additive -- each
call adds to existing delivery totals") and § "Simulation responses".

The mock adapter already reads a stored delivery report per media buy
(``delivery_simulation_configs``, ``MockAdServer._load_delivery_simulation``) and returns
it from ``get_media_buy_delivery`` verbatim. This scenario adds the call's figures to that
report through ``MediaBuyUoW.delivery_simulations``, so ``get_media_buy_delivery`` serves
them through its ordinary path.

KNOWN CEILINGS:

- Undated. ``delivery_date`` is echoed back but not stored per date: the report is one
  cumulative snapshot, which the spec allows ("Implementations that only store legacy
  undated simulations continue to expose their cumulative totals when a caller supplies
  date bounds").
- A buy with several packages gets the additive counters split evenly across them, the
  remainder on the first, since the scenario names no package.
- Parameters with no place on the report (``vendor_metric_values``, ``dooh_metrics``,
  ``not_yet_measurable_vendor_metrics`` and their per-package forms) are reported back in
  ``message`` as not applied.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from adcp.server import TestControllerError

from src.compliance_testing.media_buys import held_media_buy
from src.core.config import get_settings
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.resolved_identity import AccountIdentity
from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    DeliveryTotals,
    ReportingPeriod,
)

#: Counters each call adds to the running totals.
_ADDITIVE = ("impressions", "clicks", "conversions", "conversion_value", "commissionable_value", "plays")
#: Measurements each call replaces: the latest state, not a sum.
_LATEST = ("reach", "frequency", "reach_unit", "reach_window", "viewability")


def _split(total: int, parts: int) -> list[int]:
    share, remainder = divmod(total, parts)
    return [share + (remainder if i == 0 else 0) for i in range(parts)]


def _period(start: datetime | None, end: datetime | None) -> ReportingPeriod:
    """The flight so far: from the buy's start to its end, or to now when that is later."""
    now = datetime.now(UTC)
    return ReportingPeriod(start=start or now, end=max(end or now, now))


def _running_totals(previous: DeliveryTotals | None, given: dict[str, Any]) -> dict[str, Any]:
    """*previous* plus this call: additive counters summed, latest measurements replaced."""
    totals: dict[str, Any] = {}
    for name in (*_ADDITIVE, "spend", *_LATEST):
        value = getattr(previous, name, None) if previous is not None else None
        if value is not None:
            totals[name] = value
    for name in _ADDITIVE:
        if name in given:
            totals[name] = (totals.get(name) or 0) + given[name]
    totals.update({name: given[name] for name in _LATEST if name in given})
    totals["impressions"] = totals.get("impressions") or 0
    return totals


def simulate_delivery(identity: AccountIdentity, media_buy_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Add *params* to the delivery the mock ad server reports for *media_buy_id*; the SimulationSuccess body."""
    if not get_settings().mock_delivery_seed_enabled:
        raise TestControllerError(
            "INVALID_STATE",
            "this deployment's mock ad server does not read simulated delivery, so get_media_buy_delivery "
            "could not reflect it",
        )
    given = {name: value for name, value in params.items() if value is not None}
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None and uow.delivery_simulations is not None
        buy = held_media_buy(uow, identity, media_buy_id)
        package_ids = [p.package_id for p in uow.media_buys.get_packages(media_buy_id)]
        if "viewability" in given and len(package_ids) > 1:
            raise TestControllerError(
                "INVALID_PARAMS",
                "viewability is media-buy-scoped only for a buy with one package; this one has several",
            )
        currency = str(buy.currency or "USD")
        spend = given.get("reported_spend") or {}
        if spend and str(spend.get("currency", currency)) != currency:
            raise TestControllerError(
                "INVALID_PARAMS", f"reported_spend.currency {spend.get('currency')!r} is not the buy's {currency!r}"
            )
        previous = uow.delivery_simulations.load(media_buy_id)
        totals = _running_totals(previous.totals if previous is not None else None, given)
        amount = Decimal(str(totals.get("spend") or 0)) + Decimal(str(spend.get("amount") or 0))
        totals["spend"] = float(amount)
        packages = package_ids or [f"{media_buy_id}_pkg_1"]
        impressions = _split(int(totals["impressions"]), len(packages))
        # Preserve sub-cent amounts. Split whole units of the finest reported
        # precision (at least cents) and leave the remainder on the first package.
        scale = max(2, -int(amount.as_tuple().exponent))
        units = _split(int(amount.scaleb(scale)), len(packages))
        spends = [float(Decimal(share).scaleb(-scale)) for share in units]
        report = AdapterGetMediaBuyDeliveryResponse(
            media_buy_id=media_buy_id,
            reporting_period=_period(buy.start_time, buy.end_time),
            totals=DeliveryTotals.model_validate(totals),
            by_package=[
                AdapterPackageDelivery(package_id=package_id, impressions=count, spend=amount)
                for package_id, count, amount in zip(packages, impressions, spends, strict=True)
            ],
            currency=currency,
        )
        uow.delivery_simulations.record(report)
    cumulative = {name: totals[name] for name in (*_ADDITIVE, *_LATEST) if name in totals}
    cumulative["reported_spend"] = {"amount": totals["spend"], "currency": currency}
    unapplied = sorted(set(given) - {"delivery_date", "reported_spend", *_ADDITIVE, *_LATEST})
    note = f"; not applied: {', '.join(unapplied)}" if unapplied else ""
    return {
        "simulated": given,
        "cumulative": cumulative,
        "message": f"delivery simulated for {media_buy_id!r}{note}",
    }
