"""Booked vendor identifiers and reports for delivery service fixtures."""

from collections.abc import Iterable

from sqlalchemy.orm import Session

from src.core.adapter_types import DeliveryReport, DeliveryRow, Placement
from src.core.database.models import MediaBuy
from src.core.database.repositories.media_buy import MediaBuyRepository
from src.core.database.repositories.placement import PlacementRepository
from src.core.schemas import DeliveryTotals
from tests.factories import AdapterConfigFactory


def booked_placement(media_buy_id: str, package_ids: Iterable[str], connection_id: str) -> Placement:
    return Placement(
        connection_id=connection_id,
        media_buy_id=media_buy_id,
        order_id=f"order-{media_buy_id}",
        advertiser_id="test-advertiser",
        line_items={key: (f"line-{media_buy_id}-{key}",) for key in package_ids},
    )


def delivery_report(
    media_buy_id: str = "mb_001",
    impressions: int = 5000,
    spend: float = 250.0,
    clicks: int | None = 50,
    packages: list[dict] | None = None,
) -> DeliveryReport:
    if packages is None:
        packages = [{"package_id": "pkg_001", "impressions": impressions, "spend": spend}]
    placed = booked_placement(media_buy_id, (row["package_id"] for row in packages), "test-connection")
    return DeliveryReport(
        rows={
            placed.line_items[row["package_id"]][0]: DeliveryRow(
                metrics=DeliveryTotals(impressions=row["impressions"], spend=row["spend"])
            )
            for row in packages
        },
        totals=DeliveryTotals(impressions=impressions, spend=spend, clicks=clicks),
        currency="USD",
    )


def seed_reporting_placement(session: Session, buy: MediaBuy) -> Placement:
    """Persist the vendor line items of a buy that a reporting fixture says has been booked."""
    connection = buy.tenant.adapter_config or AdapterConfigFactory(tenant=buy.tenant, adapter_type="mock")
    packages = MediaBuyRepository(session, buy.tenant_id).get_packages(buy.media_buy_id)
    placed = booked_placement(buy.media_buy_id, (row.package_id for row in packages), connection.connection_id)
    repo = PlacementRepository(session, buy.tenant_id)
    existing = repo.get(buy.media_buy_id, connection.connection_id)
    if existing is not None:
        placed = existing.model_copy(update={"line_items": {**placed.line_items, **existing.line_items}})
    repo.save(placed)
    return placed


def booked_package_items(session: Session, tenant_id: str, media_buy_id: str) -> dict[str, str]:
    """The actual IDs of a fixture that books one vendor line per package."""
    items = {}
    for placed in PlacementRepository(session, tenant_id).list_for_buy(media_buy_id):
        for package_id, line_items in placed.line_items.items():
            assert package_id not in items, f"Expected a single connection for package {package_id}"
            if line_items:
                [items[package_id]] = line_items
    return items
