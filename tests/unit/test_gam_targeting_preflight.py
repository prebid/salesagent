"""The existing renderer refusal must also gate planning and manual approval.

These pure checks grade the typed policy seam. A5 owns the buyer-wire envelope
and no-order witness; no live vendor operation is needed for this regression.
"""

from datetime import UTC, datetime
from decimal import Decimal
from functools import partial

import pytest

from src.adapters.base import AdapterCreateRequest
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.gam.managers.targeting import GAMTargetingManager
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.exceptions import AdCPCapabilityNotSupportedError
from src.core.schemas import MediaPackage, Principal, TargetingInput


@pytest.mark.parametrize("checkpoint", ["validate_targeting", "build_targeting", "adapter_preflight"])
@pytest.mark.parametrize(
    ("fields", "capability", "rejected"),
    [
        ({"device_type_any_of": ["mobile"]}, "device_type_any_of", ["mobile"]),
        ({"device_platform": ["ios"]}, "device_platform", ["mobile", "tablet"]),
        (
            {"device_type_any_of": ["desktop"], "device_platform": ["ios"]},
            "device_type_any_of",
            ["desktop"],
        ),
        ({"os_any_of": ["iOS"]}, "os_any_of", ["iOS"]),
        ({"browser_any_of": ["Safari"]}, "browser_any_of", ["Safari"]),
        ({"content_cat_any_of": ["IAB1"]}, "content_cat_any_of", ["IAB1"]),
        ({"keywords_any_of": ["sports"]}, "keywords_any_of", ["sports"]),
        ({"geo_postal_areas": [{"system": "us_zip", "values": ["10001"]}]}, "geo_postal_areas", None),
        (
            {"geo_postal_areas_exclude": [{"system": "us_zip", "values": ["10001"]}]},
            "geo_postal_areas_exclude",
            None,
        ),
        ({"audiences_any_of": ["sports"]}, "audiences", ["sports"]),
        ({"signals": ["signal"]}, "audiences", ["signal"]),
        ({"audiences_any_of": ["sports"], "signals": ["signal"]}, "audiences", ["sports", "signal"]),
        ({"media_type_any_of": ["display", "video"]}, "media_type_any_of", ["display", "video"]),
        ({"media_type_any_of": ["audio"]}, "media_type", "audio"),
        ({"geo_countries": ["ZZ"], "os_any_of": ["iOS"]}, "os_any_of", ["iOS"]),
        ({"device_platform": ["unknown"]}, None, None),
    ],
    ids=[
        "device",
        "platform",
        "device-precedence",
        "os",
        "browser",
        "content",
        "keywords",
        "postal",
        "postal-exclude",
        "audience",
        "signal",
        "audience-and-signal",
        "multiple-media",
        "unsupported-media",
        "structural-before-geo",
        "unknown-platform",
    ],
)
def test_targeting_refusal_precedes_planning_acceptance(checkpoint, fields, capability, rejected):
    overlay = TargetingInput(**fields)
    adapter = None
    if checkpoint == "adapter_preflight":
        adapter = GoogleAdManager(
            GAMConnectionConfig(network_code="123456"),
            Principal(principal_id="buyer", name="Buyer", platform_mappings={}),
            network_code="123456",
            tenant_id="targeting-preflight",
            targeting_config={},
            tenant_ai_config=None,
        )
        package = MediaPackage(
            package_id="package",
            name="Package",
            delivery_type="non_guaranteed",
            cpm=1,
            impressions=1000,
            format_ids=[],
            targeting_overlay=overlay,
        )
        check = partial(
            adapter.validate_media_buy_request,
            AdapterCreateRequest.from_persisted_request({}, total_budget=Decimal("1")),
            [package],
            datetime(2030, 1, 1, tzinfo=UTC),
            datetime(2030, 1, 2, tzinfo=UTC),
            creatives_by_package={},
        )
    else:
        manager = GAMTargetingManager(tenant_id="targeting-preflight", targeting_config={})
        check = partial(getattr(manager, checkpoint), overlay)

    if capability is None:
        assert check() == ({} if checkpoint == "build_targeting" else [])
    else:
        with pytest.raises(AdCPCapabilityNotSupportedError) as caught:
            check()
        assert caught.value.error_code == "UNSUPPORTED_FEATURE"
        assert caught.value.recovery == "correctable"
        assert caught.value.details.capability == capability
        assert caught.value.details.rejected_value == rejected
        assert caught.value.details.accepted_values == (
            ["display", "native", "video"] if capability == "media_type" else None
        )

    if adapter is not None:
        assert "client_manager" not in adapter.__dict__
        assert "targeting_manager" not in adapter.__dict__
