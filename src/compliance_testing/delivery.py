"""Add a sandbox delivery batch to the report read by the mock ad server."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from adcp.server import TestControllerError
from pydantic import ValidationError

from src.compliance_testing.media_buys import held_media_buy
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.delivery_simulation import AMOUNTS, COUNTERS, LATEST, SINGLE_PACKAGE, simulated_report
from src.core.resolved_identity import AccountIdentity
from src.core.schemas.delivery import (
    AdapterGetMediaBuyDeliveryResponse,
    AdapterPackageDelivery,
    DeliveryTotals,
    ReportingPeriod,
)


def simulate_delivery(identity: AccountIdentity, media_buy_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Validate the whole request before committing a batch, including optional metrics."""
    given = {name: value for name, value in params.items() if value is not None}
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None and uow.delivery_simulations is not None
        buy = held_media_buy(uow, identity, media_buy_id)
        # Serialize concurrent increments, including the first write when no report exists.
        uow.media_buys.lock_revision(media_buy_id)
        packages = sorted(p.package_id for p in uow.media_buys.get_packages(media_buy_id)) or [f"{media_buy_id}_pkg_1"]
        unsupported = given.keys() - {"delivery_date", "reported_spend", *COUNTERS, *AMOUNTS, *LATEST}
        if len(packages) > 1:
            unsupported.update(given.keys() & set(SINGLE_PACKAGE))
        if unsupported:
            raise TestControllerError(
                "INVALID_PARAMS", f"cannot simulate for this buy: {', '.join(sorted(unsupported))}"
            )
        currency = str(buy.currency or "USD")
        spend = given.get("reported_spend") or {}
        if spend.get("currency", currency) != currency:
            raise TestControllerError("INVALID_PARAMS", f"reported_spend.currency must be {currency}")
        now = datetime.now(UTC)
        template = AdapterGetMediaBuyDeliveryResponse(
            media_buy_id=media_buy_id,
            reporting_period=ReportingPeriod(start=buy.start_time or now, end=max(buy.end_time or now, now)),
            totals=DeliveryTotals(impressions=0, spend=0),
            by_package=[AdapterPackageDelivery(package_id=pid, impressions=0, spend=0) for pid in packages],
            currency=currency,
        )
        try:
            if "delivery_date" in given:
                given["delivery_date"] = date.fromisoformat(str(given["delivery_date"])).isoformat()
            batches = [*uow.delivery_simulations.batches(media_buy_id), given]
            report = simulated_report(template, batches)
        except (ValidationError, ValueError) as exc:
            raise TestControllerError("INVALID_PARAMS", "invalid delivery date or metrics") from exc
        uow.delivery_simulations.record(report, batches=batches)
    cumulative = {name: value for name, value in report.totals if value is not None and name != "spend"}
    cumulative["reported_spend"] = {"amount": report.totals.spend, "currency": currency}
    return {"simulated": given, "cumulative": cumulative, "message": f"delivery simulated for {media_buy_id!r}"}
