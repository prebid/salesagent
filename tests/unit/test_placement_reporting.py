"""Reporting joins use only vendor IDs from the placement on that connection."""

from datetime import UTC, datetime

from src.core.adapter_types import DeliveryReport, DeliveryRow, Placement, SnapshotReport
from src.core.placement_reporting import package_delivery, package_snapshots
from src.core.schemas import DeliveryTotals, Snapshot


def test_each_connection_joins_its_own_rows_and_missing_rows_contribute_zero():
    first = Placement(
        connection_id="first",
        media_buy_id="buy",
        advertiser_id="a",
        order_id="o1",
        line_items={"first-pkg": ("same-id", "missing"), "empty-pkg": ("unused",)},
    )
    second = Placement(
        connection_id="second",
        media_buy_id="buy",
        advertiser_id="a",
        order_id="o2",
        line_items={"second-pkg": ("same-id",), "first-pkg": ("extra",)},
    )
    metrics = DeliveryTotals(impressions=10, spend=3)
    other = DeliveryTotals(impressions=2, spend=1)
    first_report = DeliveryReport(currency="USD", totals=metrics, rows={"same-id": DeliveryRow(metrics=metrics)})
    second_report = DeliveryReport(
        currency="USD",
        totals=DeliveryTotals(impressions=4, spend=2),
        rows={"same-id": DeliveryRow(metrics=other), "extra": DeliveryRow(metrics=other)},
    )
    result = package_delivery([(first, first_report), (second, second_report)])
    assert {key: (row.metrics.impressions, row.metrics.spend) for key, row in result.items()} == {
        "first-pkg": (12, 4),
        "second-pkg": (2, 1),
        "empty-pkg": (0, 0),
    }

    now = datetime.now(UTC)
    reported = Snapshot(as_of=now, staleness_seconds=60, impressions=3, spend=1)
    snapshots = package_snapshots(
        [(first, SnapshotReport(rows={"same-id": reported})), (second, SnapshotReport(rows={"extra": reported}))],
        now,
    )
    assert snapshots["buy"]["first-pkg"].impressions == 6
    assert snapshots["buy"]["empty-pkg"].impressions == 0
    assert snapshots["buy"]["second-pkg"].impressions == 0


def test_temporary_unavailability_of_one_booked_line_prevents_a_partial_package_snapshot():
    now = datetime.now(UTC)
    placed = Placement(
        connection_id="route",
        media_buy_id="buy",
        advertiser_id="a",
        order_id="order",
        line_items={"mixed": ("ok", "waiting"), "zero": ("no-rows",), "unbooked": ()},
    )
    report = SnapshotReport(
        rows={
            "ok": Snapshot(as_of=now, staleness_seconds=0, impressions=2, spend=1),
            "waiting": None,
        }
    )
    result = package_snapshots([(placed, report)], now)
    assert set(result["buy"]) == {"zero"}
    assert result["buy"]["zero"].impressions == 0
