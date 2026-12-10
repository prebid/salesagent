"""Update request and creative schema contracts. Seller behavior runs against PostgreSQL."""

from datetime import datetime

import pytest
from adcp.types.domains.creative.list_creatives_response import Creative as LibraryCreative
from pydantic import ValidationError

from src.core.schemas import AdCPPackageUpdate, Creative, UpdateMediaBuyRequest


@pytest.mark.parametrize("field", ["start_time", "end_time"])
def test_flight_requires_timezone_aware_datetime(field):
    with pytest.raises(ValidationError, match=f"{field} must be timezone-aware"):
        UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key="test-idem-key-0001",
            media_buy_id="mb_time",
            **{field: datetime(2025, 6, 1)},
        )


def test_package_update_preserves_identity_and_only_accepts_mutable_fields():
    package = AdCPPackageUpdate(package_id="pkg_1", creative_ids=["c1"])
    assert (package.package_id, package.creative_ids) == ("pkg_1", ["c1"])
    assert "product_id" not in AdCPPackageUpdate.model_fields


def test_creative_extends_the_pinned_listing_type():
    assert issubclass(Creative, LibraryCreative)
