from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import Field, JsonValue

from src.adapters.base import (
    AdServerAdapter,
    BaseConnectionConfig,
    BaseProductConfig,
    CreativeEngineAdapter,
)
from src.adapters.campaign_booking import (
    CampaignFlightPlan,
    FlightUpdate,
    NoCreativeUpload,
    book_flights,
    execute_flight_changes,
    plan_flight_changes,
    plan_unavailable_traffic,
    refusal,
)
from src.adapters.vendor_http import VendorHttpClient, require_vendor
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CatalogEntry,
    CreativePlan,
    DeliveryReport,
    DeliveryRow,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.exceptions import (
    AdCPConfigurationError,
)
from src.core.placement_reporting import delivery_totals
from src.core.schemas import DeliveryTotals, Principal, ReportingPeriod, Snapshot, Targeting
from src.core.utils.frequency_cap import suppress_cooldown_minutes


class KevelConnectionConfig(BaseConnectionConfig):
    """Connection settings used by the registered Kevel client."""

    base_url: str = "https://api.kevel.co/v1"
    network_id: int
    api_key: str = Field(repr=False)
    currency: str = "USD"
    frequency_capping_enabled: bool = False
    userdb_enabled: bool = False


class KevelProductConfig(BaseProductConfig):
    """The actual priority ID configured on this Kevel network."""

    priority_id: int | None = Field(default=None, gt=0)


class KevelCampaign(CampaignFlightPlan):
    """Executable Kevel campaign and flight payloads."""


class Kevel(AdServerAdapter[KevelProductConfig]):
    """
    Adapter for interacting with the Kevel Management API.
    """

    adapter_name = "kevel"
    connection_config_class = KevelConnectionConfig
    product_config_class = KevelProductConfig

    # Kevel specializes in social and retail_media
    # V3 channel names: native → social, retail → retail_media
    default_channels = ["social", "retail_media"]

    def __init__(
        self,
        config: dict[str, Any],
        principal: Principal,
        creative_engine: CreativeEngineAdapter | None = None,
        tenant_id: str | None = None,
    ):
        super().__init__(config, principal, creative_engine, tenant_id)

        # Get Kevel configuration
        self.network_id = self.config.get("network_id")
        self.api_key = self.config.get("api_key")
        self.base_url = self.config.get("base_url", "https://api.kevel.co/v1")

        # Feature flags
        self.userdb_enabled = self.config.get("userdb_enabled", False)
        self.frequency_capping_enabled = self.config.get("frequency_capping_enabled", False)

        self.network_id = self._require_config(self.network_id, field="network_id")
        self.api_key = self._require_config(self.api_key, field="api_key")
        self._vendor: VendorHttpClient | None = VendorHttpClient(
            base_url=self.base_url,
            headers={"X-Adzerk-ApiKey": self.api_key, "Content-Type": "application/json"},
        )

    @staticmethod
    def _geo(overlay: Targeting) -> list[JsonValue]:
        # Kevel's array is an OR. More-specific criteria must replace, not
        # accompany, a whole-country entry that would broaden the audience.
        if overlay.geo_metros:
            return [
                {"CountryCode": "US", "MetroCode": int(value), "IsExclude": False}
                for metro in overlay.geo_metros
                for value in metro.values
            ]
        if overlay.geo_regions:
            return [
                {
                    "CountryCode": region.root.split("-", 1)[0],
                    "Region": region.root.split("-", 1)[1],
                    "IsExclude": False,
                }
                for region in overlay.geo_regions
            ]
        return [{"CountryCode": country.root, "IsExclude": False} for country in overlay.geo_countries or ()]

    def plan(self, buy: BuyToPlace[KevelProductConfig]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        problems = []
        if buy.currency != self.config.get("currency", "USD"):
            problems.append(refusal("currency"))
        flights: dict[str, dict[str, JsonValue]] = {}
        for package in buy.packages:
            config = package.product_config
            if config.priority_id is None:
                problems.append(refusal("priority_id", package.package_id, configuration=True))
            if package.pricing.option.pricing_model != "cpm":
                problems.append(refusal("pricing_model", package.package_id))
            if (package.pacing or "even") != "even":
                problems.append(refusal("pacing", package.package_id))
            if package.creatives:
                problems.append(refusal("creatives", package.package_id))
            flight: dict[str, JsonValue] = {
                "Name": f"{package.name} [{package.package_id}]",
                "PriorityId": config.priority_id,
                "GoalType": 1,
                "RateType": 2,
                "Impressions": package.volume,
                "Price": float(package.unit_cost),
                "EndDateISO": buy.end_time.astimezone(UTC).isoformat(),
                "IsActive": not package.paused,
            }
            overlay = package.targeting_overlay
            if overlay is not None:
                supported = {"geo_countries", "geo_regions", "geo_metros", "frequency_cap"}
                for field in sorted(overlay.model_fields_set - supported):
                    problems.append(refusal(field, package.package_id))
                countries = {country.root for country in overlay.geo_countries or ()}
                regions = [region.root for region in overlay.geo_regions or ()]
                if overlay.geo_metros and (
                    regions
                    or (countries and "US" not in countries)
                    or any(
                        m.system != "nielsen_dma" or any(not v.isdecimal() for v in m.values)
                        for m in overlay.geo_metros
                    )
                ):
                    problems.append(refusal("geo_metros", package.package_id))
                elif any(
                    "-" not in region or (countries and region.split("-", 1)[0] not in countries) for region in regions
                ):
                    problems.append(refusal("geo_regions", package.package_id))
                elif geo := self._geo(overlay):
                    flight["GeoTargeting"] = geo
                if cap := overlay.frequency_cap:
                    cooldown = suppress_cooldown_minutes(cap)
                    if (
                        not self.frequency_capping_enabled
                        or cooldown is None
                        or not cooldown.is_integer()
                        or cap.max_impressions is not None
                    ):
                        problems.append(refusal("frequency_cap", package.package_id))
                    else:
                        flight.update(IsFreqCap=True, FreqCap=1, FreqCapType=3, FreqCapDuration=int(cooldown))
            flights[package.package_id] = flight
        if not buy.advertiser_id.isdecimal() or int(buy.advertiser_id) <= 0:
            problems.append(refusal("advertiser_id", configuration=True))
        if problems:
            return PlanRefusal(problems=tuple(problems))
        return KevelCampaign(
            connection_id=buy.connection_id,
            media_buy_id=buy.media_buy_id,
            advertiser_id=buy.advertiser_id,
            start_time=buy.start_time,
            campaign={
                "AdvertiserId": int(buy.advertiser_id),
                "Name": f"AdCP-{buy.connection_id}-{buy.media_buy_id}",
                "IsActive": False,
            },
            flights=flights,
        )

    def _rows(self, path: str, **filters: str) -> Iterator[dict[str, Any]]:
        vendor = require_vendor(self._vendor, vendor="Kevel")
        page = 1
        while True:
            result = vendor.call("GET", path, params={**filters, "page": str(page)}).json()
            if not result["items"]:
                return
            if result["page"] != page:
                raise AdCPConfigurationError(field="page")
            yield from (row for row in result["items"] if not row.get("IsDeleted"))
            page += 1

    def execute(self, plan: Plan) -> Placement:
        if not isinstance(plan, KevelCampaign):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.connection_id)
        vendor = require_vendor(self._vendor, vendor="Kevel")

        def create_flight(flight: dict[str, JsonValue], order_id: int, start: datetime) -> dict[str, Any]:
            payload: dict[str, JsonValue] = {**flight, "CampaignId": order_id, "StartDateISO": start.isoformat()}
            return vendor.call("POST", "/flight", json=payload).json()

        return book_flights(
            plan,
            id_key="Id",
            name_key="Name",
            created_key="Created",
            find_campaigns=lambda: self._rows("/campaign", AdvertiserId=plan.advertiser_id),
            find_flights=lambda order: self._rows(f"/campaign/{order}/flight"),
            create_campaign=lambda: vendor.call("POST", "/campaign", json=plan.campaign).json(),
            create_flight=create_flight,
            undo=lambda order: vendor.call("PUT", f"/campaign/{order}", json={"IsDeleted": True}),
        )

    def sync_catalog(self) -> Iterator[CatalogEntry]:
        for site in self._rows("/site"):
            yield CatalogEntry(kind="site", object_id=str(site["Id"]), name=site["Title"])

    def _counts(self, placed: Placement, period: ReportingPeriod | None = None) -> dict[str, DeliveryTotals]:
        self._require_connection(placed.connection_id)
        vendor = require_vendor(self._vendor, vendor="Kevel")
        params = {"start": period.start.date().isoformat(), "end": period.end.date().isoformat()} if period else None
        rows = {}
        for lines in placed.line_items.values():
            for line in lines:
                counts = vendor.call("GET", f"/instantcounts/flight/{line}", params=params).json()["flights"]
                if line in counts:
                    row = counts[line].get("total", counts[line])
                    rows[line] = DeliveryTotals(
                        impressions=row["impressions"],
                        spend=row["revenue"],
                        clicks=row["clicks"],
                        conversions=row.get("conversions"),
                    )
        return rows

    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        rows = self._counts(placed, period)
        return DeliveryReport(
            rows={key: DeliveryRow(metrics=row) for key, row in rows.items()},
            totals=delivery_totals(list(rows.values())),
            currency=self.config.get("currency", "USD"),
        )

    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        now = datetime.now(UTC)
        rows = {}
        for placement in placed:
            for line, metrics in self._counts(placement).items():
                rows[line] = Snapshot(
                    as_of=now,
                    impressions=metrics.impressions,
                    spend=metrics.spend,
                    clicks=metrics.clicks,
                    currency=self.config.get("currency", "USD"),
                    staleness_seconds=300,
                )
        return SnapshotReport(rows=rows)

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return plan_flight_changes(
            placed,
            changes,
            flight_path="/flight",
            active_field="IsActive",
            enabled=True,
            paused=False,
            volume_field="Impressions",
            campaign_activation=(f"/campaign/{placed.order_id}", "IsActive", True),
            campaign_pause_field="IsActive",
        )

    def execute_update(self, plan: UpdatePlan) -> Placement:
        if not isinstance(plan, FlightUpdate):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.placed.connection_id)
        return execute_flight_changes(require_vendor(self._vendor, vendor="Kevel"), plan, versioned=False)

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return plan_unavailable_traffic(placed, assignments)

    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        if not isinstance(plan, NoCreativeUpload):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.placed.connection_id)
        return ()
