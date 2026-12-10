"""Broadstreet campaigns, zone inventory, and seller-advertised creative formats."""

from collections.abc import Iterator, Sequence
from typing import Any

from adcp.types import (
    AudioFormatAsset,
    HtmlFormatAsset,
    ImageFormatAsset,
    TextFormatAsset,
    UrlFormatAsset,
    VideoFormatAsset,
)
from adcp.types.domains.core.canonical_projection_ref import CanonicalProjectionReference

from src.adapters.base import AdapterCapabilities, AdServerAdapter, CreativeEngineAdapter, TargetingCapabilities
from src.adapters.broadstreet import operations
from src.adapters.broadstreet.client import BroadstreetClient
from src.adapters.broadstreet.schemas import BroadstreetConnectionConfig, BroadstreetProductConfig
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CatalogEntry,
    CreativePlan,
    DeliveryReport,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas import Format, FormatId, Principal, ReportingPeriod

# Each pinned ``Format.assets`` variant carries a Literal ``asset_type`` discriminator, so
# the class IS the asset type and there is no enum to pass. Six of the twenty-one the union
# models: the ones Broadstreet's templates name.
_ASSET_TYPE_TO_CLASS: dict[str, type] = {
    "image": ImageFormatAsset,
    "video": VideoFormatAsset,
    "audio": AudioFormatAsset,
    "text": TextFormatAsset,
    "html": HtmlFormatAsset,
    "url": UrlFormatAsset,
}


def _infer_asset_type(asset_id: str) -> str:
    """The asset type a Broadstreet template's asset id names.

    Broadstreet templates carry asset ids, not types (``front_image``, ``youtube_url``,
    ``headline``), so the type is read off the id's naming convention. Order matters:
    ``youtube_url`` is a video, not a url.
    """
    asset_lower = asset_id.lower()
    if "image" in asset_lower or "logo" in asset_lower:
        return "image"
    elif "video" in asset_lower or "youtube" in asset_lower:
        return "video"
    elif "url" in asset_lower or "click" in asset_lower:
        return "url"
    elif "html" in asset_lower:
        return "html"
    else:
        return "text"  # Default to text for headlines, body, captions, etc.


def _make_format_asset(
    asset_id: str, *, required: bool
) -> ImageFormatAsset | VideoFormatAsset | AudioFormatAsset | TextFormatAsset | HtmlFormatAsset | UrlFormatAsset:  # type: ignore[valid-type]
    """The pinned ``Format.assets`` variant for one Broadstreet template asset."""
    asset_type = _infer_asset_type(asset_id)
    cls = _ASSET_TYPE_TO_CLASS.get(asset_type, TextFormatAsset)  # default to text
    return cls(
        item_type="individual",
        asset_id=asset_id,
        asset_type=asset_type,
        required=required,
    )


class BroadstreetAdapter(AdServerAdapter[BroadstreetProductConfig]):
    """Adapter for interacting with the Broadstreet Ads API.

    Broadstreet is a simple ad server focused on local and B2B publishers.
    It operates synchronously (no webhooks) with zone-based targeting.
    """

    adapter_name = "broadstreet"

    # Broadstreet specializes in display advertising
    default_channels = ["display"]

    # Schema and capabilities
    connection_config_class = BroadstreetConnectionConfig
    product_config_class = BroadstreetProductConfig
    capabilities = AdapterCapabilities(
        supports_inventory_sync=True,
        supports_inventory_profiles=True,
        inventory_entity_label="Zones",
        supports_custom_targeting=False,
        supports_geo_targeting=False,
        supports_dynamic_products=False,
        supported_pricing_models=sorted(operations.pricing_models()),
        supports_webhooks=False,
        supports_realtime_reporting=True,
    )

    def __init__(
        self,
        config: dict[str, Any],
        principal: Principal,
        creative_engine: CreativeEngineAdapter | None = None,
        tenant_id: str | None = None,
    ):
        """Initialize the Broadstreet adapter.

        Args:
            config: Adapter configuration containing api_key, network_id, etc.
            principal: Principal (advertiser) making the request
            creative_engine: Optional creative processing engine
            tenant_id: Tenant ID for multi-tenant context
        """
        super().__init__(config, principal, creative_engine, tenant_id)

        # Catalog discovery requires only the selected network's credentials. Buy
        # operations take the advertiser from their carrier or stored placement.
        self.client = BroadstreetClient(
            access_token=self._require_config(config.get("api_key"), field="api_key"),
            network_id=self._require_config(config.get("network_id"), field="network_id"),
        )

    def sync_catalog(self) -> Iterator[CatalogEntry]:
        return operations.catalog(self.client)

    def plan(self, buy: BuyToPlace[BroadstreetProductConfig]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        return operations.plan_buy(buy)

    def execute(self, plan: Plan) -> Placement:
        if isinstance(plan, operations.CampaignPlan):
            self._require_connection(plan.buy.connection_id)
        return operations.execute_buy(self.client, plan)

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return operations.plan_update(placed, changes)

    def execute_update(self, plan: UpdatePlan) -> Placement:
        if isinstance(plan, operations.CampaignUpdate):
            self._require_connection(plan.placed.connection_id)
        return operations.execute_update(self.client, plan)

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return operations.plan_creatives(assignments)

    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        return operations.execute_creatives(plan)

    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        self._require_connection(placed.connection_id)
        return operations.report(self.client, placed, period)

    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        for placement in placed:
            self._require_connection(placement.connection_id)
        return operations.snapshot(self.client, placed)

    @staticmethod
    def get_supported_pricing_models() -> set[str]:
        """Return supported pricing models.

        Broadstreet supports CPM and flat rate pricing.
        """
        return operations.pricing_models()

    @staticmethod
    def get_targeting_capabilities() -> TargetingCapabilities:
        """Products select zones. The campaign planner accepts no buyer targeting overlay."""
        return TargetingCapabilities()

    @classmethod
    def creative_formats(cls, tenant_id: str) -> list[Format]:
        """Broadstreet's templates as this tenant's adapter-served AdCP formats.

        THE ONE BUILDER. ``list_creative_formats`` used to compose these inline
        (``src/core/tools/creative_formats.py``) while this adapter composed them again as
        dicts nothing read, and the two had drifted: the dicts carried a pre-3.2
        ``type: "display"`` key the pinned ``Format`` does not declare, and NEITHER set
        ``canonical``. The catalogue is built here once now, and both consumers of one --
        discovery and ``sync_creatives`` -- read it through
        ``adapter_served_creative_formats``, so the formats this seller advertises are
        exactly the formats a creative may name (salesagent-zthsk).

        ``canonical.kind`` comes from the template's own ``canonical_kind``, which is the
        adapter declaring its own projection in process -- see ``BROADSTREET_TEMPLATES``
        for why each template projects where it does. A template missing it is REFUSED:
        the base-class contract says a format whose canonical kind the adapter cannot name
        must not be served, and omitting it silently would serve a format no creative can
        then sync.
        """
        from src.adapters.broadstreet.config_schema import BROADSTREET_TEMPLATES

        agent_url = f"broadstreet://{tenant_id}"
        formats: list[Format] = []

        for template_id, template in BROADSTREET_TEMPLATES.items():
            kind = template.get("canonical_kind")
            if not kind:
                raise AdCPConfigurationError(
                    details=ConfigurationDetails(tenant_id=tenant_id, format_id=f"broadstreet_{template_id}")
                )
            assets = [
                _make_format_asset(asset_id, required=required)
                for required, key in ((True, "required_assets"), (False, "optional_assets"))
                for asset_id in template.get(key, [])
            ]
            formats.append(
                Format(
                    format_id=FormatId(
                        id=f"broadstreet_{template_id}",
                        # The WIRE STRING, not an AnyUrl: the pinned SDK (#1396, "keep the
                        # format-reference agent_url as the wire string") types
                        # FormatReferenceStructuredObject.agent_url as ``str``, so an
                        # AnyUrl is refused and its normalisation (a trailing slash on a
                        # bare origin) is no longer applied on this field.
                        agent_url=agent_url,
                    ),
                    name=str(template["name"]),
                    description=str(template["description"]) if template.get("description") else None,
                    assets=assets or None,
                    canonical=CanonicalProjectionReference(kind=str(kind)),
                    is_standard=False,  # These are Broadstreet-specific formats
                    platform_config=None,
                    requirements=None,
                )
            )

        return formats
