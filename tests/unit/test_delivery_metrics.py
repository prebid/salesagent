"""Delivery totals for a seller buy without any booked placements."""

from src.core.placement_reporting import delivery_totals


def test_unplaced_buy_has_zero_reported_delivery():
    totals = delivery_totals([])
    assert (totals.impressions, totals.spend) == (0, 0)
    assert totals.clicks is None
