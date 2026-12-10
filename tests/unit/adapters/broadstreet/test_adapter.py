"""Unit tests for Broadstreet adapter."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from adcp.types.canonical_creative import CanonicalFormatKind

from src.adapters.broadstreet import BroadstreetAdapter
from src.adapters.broadstreet.config_schema import BROADSTREET_TEMPLATES
from src.core.adapter_types import Activate, Budget, Pause, Placement, PlanRefusal, UpdatePlan
from src.core.exceptions import AdCPAdapterError, AdCPConfigurationError, AdCPInternalError
from src.core.schemas import ReportingPeriod
from tests.helpers.broadstreet_client import stub_broadstreet_client, zone_payload


@pytest.fixture
def mock_principal():
    """Create a mock principal for testing."""
    principal = MagicMock()
    principal.name = "Test Advertiser"
    principal.principal_id = "principal_123"
    principal.platform_mappings = {"broadstreet": {"advertiser_id": "adv_456"}}
    principal.get_adapter_id = lambda adapter: "adv_456" if adapter == "broadstreet" else None
    return principal


@pytest.fixture
def mock_config():
    """Create mock adapter config."""
    return {"api_key": "test_api_key", "network_id": "net_123", "default_advertiser_id": "adv_default"}


def _adapter_over_vendor(mock_principal, mock_config, *, client=None):
    """Build the adapter with its Broadstreet client replaced by a stand-in.

    The adapter builds a real ``BroadstreetClient`` in ``__init__`` and every method
    below reaches it, so a test that calls one states what the vendor answers. Returns
    the pair, because what the adapter SENT is usually the obligation.
    """
    stub = client if client is not None else stub_broadstreet_client()
    with patch("src.adapters.broadstreet.adapter.BroadstreetClient") as client_cls:
        client_cls.return_value = stub
        adapter = BroadstreetAdapter(
            config=mock_config,
            principal=mock_principal,
            tenant_id="test_tenant",
        )
    adapter.connection_id = "route"
    return adapter, stub


class TestBroadstreetAdapterInit:
    """Tests for adapter initialization."""

    def test_init_sets_the_registry_name(self, mock_principal, mock_config):
        """The adapter answers to the key ``src/adapters/__init__.py`` registers it under.

        This was ``test_init_dry_run_mode``, and its other two assertions —
        ``adapter.dry_run is True`` and ``adapter.client is None`` — named a mode the
        adapter does not have: there is no ``dry_run`` attribute, and the client is
        always a real one. Its ``advertiser_id`` assertion is the next test's subject.
        """
        adapter = BroadstreetAdapter(
            config=mock_config,
            principal=mock_principal,
            tenant_id="test_tenant",
        )

        assert adapter.adapter_name == "broadstreet"

    def test_catalog_only_connection_needs_no_advertiser(self, mock_principal, mock_config):
        mock_principal.get_adapter_id = lambda _: None
        mock_config.pop("default_advertiser_id")
        adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
        assert list(adapter.sync_catalog()) == []
        vendor.get_zones.assert_called_once_with()

    @pytest.mark.parametrize("required", ["network_id", "api_key"])
    def test_missing_vendor_credential_identifies_the_field(self, mock_principal, mock_config, required):
        mock_config.pop(required)
        with pytest.raises(AdCPConfigurationError) as error:
            _adapter_over_vendor(mock_principal, mock_config)
        assert error.value.field == required


class TestBroadstreetAdapterCapabilities:
    """Tests for adapter capability methods."""

    def test_get_supported_pricing_models(self, mock_principal, mock_config):
        """Test adapter reports supported pricing models."""
        adapter = BroadstreetAdapter(
            config=mock_config,
            principal=mock_principal,
            tenant_id="test_tenant",
        )

        models = adapter.get_supported_pricing_models()

        assert "cpm" in models
        assert "flat_rate" in models

    def test_get_targeting_capabilities(self, mock_principal, mock_config):
        """Test adapter reports targeting capabilities."""
        adapter = BroadstreetAdapter(
            config=mock_config,
            principal=mock_principal,
            tenant_id="test_tenant",
        )

        caps = adapter.get_targeting_capabilities()

        # Zone selection belongs to the product. Buyer geo overlays are refused.
        assert caps.geo_countries is False
        assert caps.geo_regions is False
        assert caps.nielsen_dma is False

    def test_default_channels(self, mock_principal, mock_config):
        """Test adapter default channels."""
        adapter = BroadstreetAdapter(
            config=mock_config,
            principal=mock_principal,
            tenant_id="test_tenant",
        )

        assert "display" in adapter.default_channels


def _placed():
    return Placement(
        connection_id="route",
        media_buy_id="buy",
        advertiser_id="booked-advertiser",
        order_id="vendor-order",
        line_items={"first": (), "second": ()},
    )


def test_native_catalog_returns_the_networks_actual_zones(mock_principal, mock_config):
    adapter, _ = _adapter_over_vendor(
        mock_principal,
        mock_config,
        client=stub_broadstreet_client(zones=[zone_payload("z1", "Banner"), zone_payload("z2", "Sidebar")]),
    )
    assert [(entry.kind, entry.object_id, entry.name) for entry in adapter.sync_catalog()] == [
        ("zone", "z1", "Banner"),
        ("zone", "z2", "Sidebar"),
    ]


@pytest.mark.parametrize(
    ("change", "before", "after"),
    [(Pause(paused=True), False, True), (Pause(paused=False), True, False), (Activate(), True, False)],
)
def test_native_pause_resume_and_activation_write_the_stored_campaign(
    mock_principal, mock_config, change, before, after
):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    placed = _placed()
    plan = adapter.plan_update(placed, [change])
    assert isinstance(plan, UpdatePlan)
    assert vendor.mock_calls == []
    vendor.get_campaign.return_value = {"id": placed.order_id, "paused": before}
    assert adapter.execute_update(plan) == placed
    vendor.update_campaign.assert_called_once_with("vendor-order", {"paused": after})


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (Pause(package_id="absent", paused=True), "PACKAGE_NOT_FOUND"),
        (Pause(package_id="first", paused=True), "UNSUPPORTED_FEATURE"),
        (Budget(package_id="first", budget=10, volume=100), "UNSUPPORTED_FEATURE"),
    ],
)
def test_package_change_cannot_act_on_a_sibling_campaign(mock_principal, mock_config, change, code):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    plan = adapter.plan_update(_placed(), [change])
    assert isinstance(plan, PlanRefusal)
    assert [problem.code for problem in plan.problems] == [code]
    assert vendor.mock_calls == []


@pytest.mark.parametrize("restore", ["confirmed", "refused", "lost_response"])
def test_response_lost_after_pause_reconciles_serving_state(mock_principal, mock_config, restore):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    placed = _placed()
    campaign = {"paused": False}
    vendor.get_campaign.side_effect = lambda _: campaign.copy()

    def update(campaign_id, values):
        assert campaign_id == placed.order_id
        if values["paused"]:
            campaign.update(values)
            raise AdCPAdapterError()
        if restore == "refused":
            raise AdCPAdapterError()
        campaign.update(values)
        if restore == "lost_response":
            raise AdCPAdapterError()
        return campaign.copy()

    vendor.update_campaign.side_effect = update
    plan = adapter.plan_update(placed, [Pause(paused=True)])
    assert isinstance(plan, UpdatePlan)
    with pytest.raises(AdCPInternalError if restore == "refused" else AdCPAdapterError):
        adapter.execute_update(plan)
    assert campaign["paused"] is (restore == "refused")


class TestBroadstreetAdapterCreativeFormats:
    """The catalogue Broadstreet serves as its own creative agent.

    ``creative_formats`` is a CLASSMETHOD and these call it as one: the catalogue is a
    property of the adapter and the tenant, and the discovery paths that read it hold no
    Principal to build an instance with.
    """

    def test_creative_formats_returns_templates(self):
        """Every template comes back, with the tenant in its pseudo-``agent_url``."""
        formats = BroadstreetAdapter.creative_formats("test_tenant")

        assert {f.format_id.id for f in formats} == {f"broadstreet_{t}" for t in BROADSTREET_TEMPLATES}
        assert {f.format_id.agent_url for f in formats} == {"broadstreet://test_tenant"}

        cube_format = next(f for f in formats if f.format_id.id == "broadstreet_cube_3d")
        assert cube_format.name == "Amazing 3D Cube Gallery"

        # Cube should have 6 required face images
        required_assets = [a for a in cube_format.assets if a.required]
        assert len(required_assets) == 6
        assert all("image" in a.asset_id for a in required_assets)

    def test_every_format_declares_its_canonical_kind(self):
        """The property the write gate depends on, for the WHOLE catalogue.

        ``core/canonical-projection-ref.json`` requires ``kind`` once a format declares a
        projection, and for a ``broadstreet://`` pseudo-URL that declaration is the only
        route to a ``format_kind`` -- the id matches no glob in
        ``registries/v1-canonical-mapping.json`` and there is no host to fetch from. A
        format served without one is refused at sync (``creative_identity_of`` raises
        UNSUPPORTED_FEATURE), so this is asserted over every template rather than one.
        """
        formats = BroadstreetAdapter.creative_formats("test_tenant")

        kinds = {f.format_id.id: f.canonical.kind for f in formats if f.canonical is not None}
        assert kinds == {
            "broadstreet_static": "image",
            "broadstreet_html": "html5",
            "broadstreet_text": "native_in_feed",
            "broadstreet_cube_3d": "image_carousel",
            "broadstreet_youtube_video": "video_hosted",
            "broadstreet_push_pin": "image",
            "broadstreet_gallery": "image_carousel",
            "broadstreet_native": "native_in_feed",
        }
        # Every kind is a member of the pinned closed vocabulary, read from the SDK rather
        # than transcribed: an unknown value would project an identity nothing can key on.
        assert set(kinds.values()) <= {k.value for k in CanonicalFormatKind}

    def test_a_template_without_a_canonical_kind_is_refused(self):
        """The adapter will not serve a format whose canonical kind it cannot name.

        Fire-probing the refusal: the only way to reach it is to remove the declaration,
        because every committed template carries one.
        """
        patched = {**BROADSTREET_TEMPLATES, "static": {**BROADSTREET_TEMPLATES["static"], "canonical_kind": None}}
        with (
            patch.dict(BROADSTREET_TEMPLATES, patched, clear=True),
            pytest.raises(AdCPConfigurationError),
        ):
            BroadstreetAdapter.creative_formats("test_tenant")

    def test_creative_formats_includes_youtube(self):
        """YouTube video format is included and requires its url asset."""
        formats = BroadstreetAdapter.creative_formats("test_tenant")

        youtube_format = next(f for f in formats if f.format_id.id == "broadstreet_youtube_video")
        assert youtube_format.name == "YouTube Video with Text"

        required = [a for a in youtube_format.assets if a.required]
        assert any(a.asset_id == "youtube_url" for a in required)

    def test_creative_formats_asset_types(self):
        """Asset types are inferred from the template's asset ids."""
        formats = BroadstreetAdapter.creative_formats("test_tenant")
        cube_format = next(f for f in formats if f.format_id.id == "broadstreet_cube_3d")
        by_id = {a.asset_id: a.asset_type for a in cube_format.assets}

        assert by_id["front_image"] == "image"
        assert by_id["front_caption"] == "text"
        assert by_id["click_url"] == "url"


def test_native_broadstreet_reports_unavailable_creative_traffic_before_vendor_writes(mock_principal, mock_config):
    from src.core.adapter_types import AssignmentToTraffic

    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    placed = _placed()
    from src.core.traffic_carrier import CreativeToTraffic, HtmlRepresentation

    carrier = CreativeToTraffic(
        creative_id="cr",
        format_kind="html",
        representation=HtmlRepresentation(content="<b>ad</b>"),
        option_sizes=(),
        option_size_ranges=(),
    )
    assignment = AssignmentToTraffic(package_id="first", creative=carrier)
    refused = adapter.plan_creatives(placed, [assignment])
    assert isinstance(refused, PlanRefusal)
    assert [(problem.code, problem.subject_id) for problem in refused.problems] == [("UNSUPPORTED_FEATURE", "cr")]
    assert vendor.mock_calls == []


@pytest.mark.parametrize(
    ("settings", "review"),
    [
        ({}, True),
        ({"automation_mode": "manual"}, True),
        ({"automation_mode": "confirmation_required"}, True),
        ({"automation_mode": "automatic"}, False),
    ],
)
def test_product_mode_requires_seller_review(settings, review):
    from src.adapters.broadstreet.schemas import BroadstreetProductConfig

    assert BroadstreetProductConfig(**settings).requires_booking_review is review


def _buy(zones: list[str]):
    from src.adapters.broadstreet.schemas import BroadstreetProductConfig
    from src.core.adapter_types import BuyToPlace, PackagePricing, PackageToPlace
    from tests.factories.product import PricingOptionRequestFactory

    package = PackageToPlace(
        package_id="one",
        product_id="product",
        name="Sidebar",
        delivery_type="guaranteed",
        product_config=BroadstreetProductConfig(targeted_zone_ids=zones),
        pricing=PackagePricing(option=PricingOptionRequestFactory.build()),
        budget=40,
        unit_cost=5,
        volume=8000,
    )
    return BuyToPlace(
        media_buy_id="buy",
        connection_id="route",
        advertiser_id="booked-advertiser",
        currency="USD",
        total_budget=40,
        start_time=datetime(2027, 1, 1, tzinfo=UTC),
        end_time=datetime(2027, 2, 1, tzinfo=UTC),
        packages=(package,),
    )


def test_native_broadstreet_refuses_an_unconfigured_zone_before_booking(mock_principal, mock_config):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    plan = adapter.plan(_buy([]))
    assert isinstance(plan, PlanRefusal)
    assert [(p.code, p.field, p.subject_id) for p in plan.problems] == [
        ("CONFIGURATION_ERROR", "targeted_zone_ids", "product")
    ]
    assert vendor.mock_calls == []


@pytest.mark.parametrize("timestamp", [{}, {"created_at": "unavailable"}, {"created_at": "2026-02-01T10:00:00"}])
def test_native_broadstreet_creates_a_paused_campaign_once_and_keeps_zone_ids_out_of_booked_lines(
    mock_principal, mock_config, timestamp
):
    from src.adapters.broadstreet.operations import CampaignPlan

    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    buy = _buy(["zone"])
    plan = adapter.plan(buy)
    assert isinstance(plan, CampaignPlan)
    assert vendor.mock_calls == []
    vendor.list_campaigns.side_effect = [[], [{"name": plan.name, "id": 0, **timestamp}]]
    vendor.create_campaign.return_value = {"id": 0, **timestamp}
    placed = adapter.execute(plan)
    assert (placed.order_id, placed.line_items) == ("0", {"one": ()})
    assert placed.creative_deadline is None
    assert adapter.execute(plan) == placed
    vendor.create_campaign.assert_called_once_with(
        "booked-advertiser", plan.name, buy.start_time.isoformat(), buy.end_time.isoformat(), paused=True
    )


def test_campaign_without_placements_has_no_vendor_snapshot_rows(mock_principal, mock_config):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    placed = _placed().model_copy(update={"line_items": {"unassigned": ()}})
    assert adapter.snapshot([placed]).rows == {}
    assert vendor.mock_calls == []


def test_native_broadstreet_keeps_campaign_and_placement_metrics_separate(mock_principal, mock_config):
    adapter, vendor = _adapter_over_vendor(mock_principal, mock_config)
    placed = Placement(
        connection_id="route",
        media_buy_id="buy",
        advertiser_id="booked-advertiser",
        order_id="campaign",
        line_items={"package": ("two",)},
    )
    vendor.campaign_records.return_value = {
        "currency": "EUR",
        "records": [
            {"placement_id": "two", "impressions": 3, "spend": 1.5},
            {"placement_id": "two", "impressions": 3, "spend": 1.5},
            {"placement_id": "other", "impressions": 8, "spend": 4},
        ],
    }
    period = ReportingPeriod(start=datetime(2027, 1, 1, tzinfo=UTC), end=datetime(2027, 1, 2, tzinfo=UTC))
    result = adapter.report(placed, period)
    assert result.totals.impressions == 14
    assert {key: (row.metrics.impressions, row.metrics.spend) for key, row in result.rows.items()} == {"two": (6, 3)}
    assert result.currency == "EUR"
    vendor.campaign_records.assert_called_once_with("campaign", "2027-01-01", "2027-01-02")
