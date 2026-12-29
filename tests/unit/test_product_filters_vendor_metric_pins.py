"""core/product-filters.json: each ``required_vendor_metrics`` entry pins ``vendor``, ``metric_id`` or both."""

import pytest
from pydantic import ValidationError

from src.core.schemas import ProductFilters


@pytest.mark.parametrize("entry", [{}, {"vendor": None, "metric_id": None}], ids=["empty", "explicit-nulls"])
def test_entry_without_a_pin_is_refused(entry):
    with pytest.raises(ValidationError, match="vendor, metric_id, or both"):
        ProductFilters(required_vendor_metrics=[{"metric_id": "attention_units"}, entry])


@pytest.mark.parametrize(
    "entry",
    [{"vendor": {"domain": "attention.example"}}, {"metric_id": "attention_units"}],
    ids=["vendor-only", "metric-only"],
)
def test_one_pin_is_enough(entry):
    assert len(ProductFilters(required_vendor_metrics=[entry]).required_vendor_metrics) == 1
