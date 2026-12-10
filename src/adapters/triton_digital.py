from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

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
    identifier,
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
    AdCPAdapterError,
    AdCPConfigurationError,
)
from src.core.placement_reporting import delivery_totals
from src.core.schemas import DeliveryTotals, Principal, ReportingPeriod, Snapshot, Targeting


class TritonConnectionConfig(BaseConnectionConfig):
    """Connection settings used by the registered Triton client."""

    auth_token: str = Field(repr=False)
    metrics_query_id: str | None = None
    currency: str = "USD"
    station_id: str | None = None
    base_url: str = "https://tap-api.api.tritondigital.com"
    organization_id: int | None = Field(default=None, gt=0)
    team_id: int | None = Field(default=None, gt=0)


class TritonProductConfig(BaseProductConfig):
    """Seller-authorized TAP inventory settings for this flight."""

    positions: tuple[Literal["preroll", "midroll", "postroll"], ...] = ()
    delivery_methods: tuple[Literal["live", "podcast", "ondemand"], ...] = ()
    priority: Literal[3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 15, 16] = 8


class TritonCampaign(CampaignFlightPlan):
    """The flight and its separately submitted listener/content targeting rules."""

    targeting: dict[str, dict[str, JsonValue]]


class TritonDigital(AdServerAdapter[TritonProductConfig]):
    """
    Adapter for interacting with the Triton Digital TAP API.
    """

    adapter_name = "triton"
    connection_config_class = TritonConnectionConfig
    product_config_class = TritonProductConfig

    # Triton Digital specializes in streaming_audio and podcast advertising
    # V3 channel names: audio → streaming_audio
    default_channels = ["streaming_audio", "podcast"]

    def __init__(
        self,
        config: dict[str, Any],
        principal: Principal,
        creative_engine: CreativeEngineAdapter | None = None,
        tenant_id: str | None = None,
    ):
        super().__init__(config, principal, creative_engine, tenant_id)

        # Get Triton configuration
        self.base_url = self.config.get("base_url", "https://tap-api.api.tritondigital.com")
        self.auth_token = self.config.get("auth_token")

        self.auth_token = self._require_config(self.auth_token, field="auth_token")
        self._vendor: VendorHttpClient | None = VendorHttpClient(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {self.auth_token}",
                "Content-Type": "application/json",
                **(
                    {"X-Scope": f"OrganizationId {self.config['organization_id']}"}
                    if self.config.get("organization_id")
                    else {}
                ),
            },
        )

        self._metrics = VendorHttpClient(
            base_url="https://metrics.api.tritondigital.com",
            headers={"Authorization": f"Bearer {self.auth_token}"},
        )

    @staticmethod
    def _listener_targeting(overlay: Targeting) -> dict[str, JsonValue]:
        dimensions = {
            "country": [c.root for c in overlay.geo_countries or ()],
            "region-iso": [r.root for r in overlay.geo_regions or ()],
            "dma": [v for metro in overlay.geo_metros or () for v in metro.values],
        }
        fields: list[JsonValue] = [
            {"type": "in", "dimension": name, "values": list(values)} for name, values in dimensions.items() if values
        ]
        return {"type": "and", "fields": fields}

    def plan(self, buy: BuyToPlace[TritonProductConfig]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        problems = []
        for field in ("organization_id", "team_id"):
            if not self.config.get(field):
                problems.append(refusal(field, configuration=True))
        if not buy.advertiser_id.isdecimal() or int(buy.advertiser_id) <= 0:
            problems.append(refusal("advertiser_id", configuration=True))
        if buy.currency != self.config.get("currency", "USD"):
            problems.append(refusal("currency"))
        flights: dict[str, dict[str, JsonValue]] = {}
        targeting: dict[str, dict[str, JsonValue]] = {}
        end = buy.end_time.astimezone(UTC)
        for package in buy.packages:
            config = package.product_config
            if not config.positions:
                problems.append(refusal("positions", package.package_id, configuration=True))
            if not config.delivery_methods:
                problems.append(refusal("delivery_methods", package.package_id, configuration=True))
            if package.pricing.option.pricing_model != "cpm":
                problems.append(refusal("pricing_model", package.package_id))
            if package.creatives:
                problems.append(refusal("creatives", package.package_id))
            rules: dict[str, JsonValue] = {}
            overlay = package.targeting_overlay
            if overlay is not None:
                for field in sorted(overlay.model_fields_set - {"geo_countries", "geo_regions", "geo_metros"}):
                    problems.append(refusal(field, package.package_id))
                if any(metro.system != "nielsen_dma" for metro in overlay.geo_metros or ()):
                    problems.append(refusal("geo_metros", package.package_id))
                if overlay.geo_countries or overlay.geo_regions or overlay.geo_metros:
                    rules["listener"] = self._listener_targeting(overlay)
            if station := self.config.get("station_id"):
                rules["content"] = {"type": "equals", "dimension": "station", "value": str(station)}
            targeting[package.package_id] = rules
            flights[package.package_id] = {
                "name": f"{package.name} [{package.package_id}]",
                "external_id": package.package_id,
                "end_date": end.date().isoformat(),
                "end_time": end.strftime("%H:%M"),
                "pricing_model": "cpm",
                "goal": package.volume,
                "net_rate": float(package.unit_cost),
                "pacing": {"even": "even", "asap": "asFastAsPossible", "front_loaded": "frontLoaded"}[
                    package.pacing or "even"
                ],
                "priority": config.priority,
                "positions": list(config.positions),
                "delivery_methods": list(config.delivery_methods),
                "status": "paused" if package.paused else "active",
            }
        if problems:
            return PlanRefusal(problems=tuple(problems))
        return TritonCampaign(
            connection_id=buy.connection_id,
            media_buy_id=buy.media_buy_id,
            advertiser_id=buy.advertiser_id,
            start_time=buy.start_time,
            campaign={
                "name": f"AdCP-{buy.connection_id}-{buy.media_buy_id}",
                "external_id": buy.media_buy_id,
                "advertiser_id": int(buy.advertiser_id),
                "team_id": int(self.config["team_id"]),
                "status": "draft",
            },
            flights=flights,
            targeting=targeting,
        )

    def _rows(self, path: str, **filters: str) -> Iterator[dict[str, Any]]:
        vendor = require_vendor(self._vendor, vendor="Triton Digital")
        start = 0
        while True:
            result = vendor.call("GET", path, params={**filters, "start": str(start)}).json()
            yield from result["data"]
            start += len(result["data"])
            if start >= result["total"]:
                return
            if not result["data"]:
                raise AdCPConfigurationError(field="start")

    def execute(self, plan: Plan) -> Placement:
        if not isinstance(plan, TritonCampaign):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.connection_id)
        vendor = require_vendor(self._vendor, vendor="Triton Digital")

        def archive(order: int) -> None:
            current = vendor.call("GET", f"/campaigns/{order}").json()
            if current["status"] != "archived":
                vendor.call("PATCH", f"/campaigns/{order}", json={"status": "archived", "version": current["version"]})

        def create_flight(flight: dict[str, JsonValue], order_id: int, start: datetime) -> dict[str, Any]:
            payload: dict[str, JsonValue] = {
                **flight,
                "campaign_id": order_id,
                "start_date": start.date().isoformat(),
                "start_time": start.strftime("%H:%M"),
            }
            created = vendor.call("POST", "/flights", json=payload).json()
            flight_id = identifier(created, "id")
            for kind, rules in plan.targeting[str(flight["external_id"])].items():
                vendor.call("POST", f"/targetings/flight/{flight_id}/{kind}", json={"rules": rules})
            return created

        return book_flights(
            plan,
            id_key="id",
            name_key="name",
            created_key="creation_time",
            find_campaigns=lambda: self._rows("/campaigns", advertiser_id=plan.advertiser_id, status="neq:archived"),
            find_flights=lambda order: self._rows("/flights", campaign_id=str(order)),
            create_campaign=lambda: vendor.call("POST", "/campaigns", json=plan.campaign).json(),
            create_flight=create_flight,
            undo=archive,
        )

    def sync_catalog(self) -> Iterator[CatalogEntry]:
        for template in self._rows("/targeting_templates", status="active"):
            yield CatalogEntry(kind="targeting_template", object_id=str(template["id"]), name=template["name"])

    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        self._require_connection(placed.connection_id)
        query = self._require_config(self.config.get("metrics_query_id"), field="metrics_query_id")
        # A saved TAP Explore query selects the Flight ID, Impressions, and Delivered Flight
        # Revenue Net columns. Its licensed Metrics API has a separate host from Booking.
        result = self._metrics.call(
            "GET",
            f"/reports/{quote(query, safe='')}",
            params={"start": period.start.date().isoformat(), "end": period.end.date().isoformat()},
        ).json()
        if result["length"] >= 100000:
            raise AdCPAdapterError()
        owned = {key for lines in placed.line_items.values() for key in lines}
        rows: dict[str, list[DeliveryTotals]] = {}
        for cells in result["data"]:
            row = {cell["name"]: cell["exportValue"] for cell in cells}
            key = str(row["Flight ID"])
            if key in owned:
                rows.setdefault(key, []).append(
                    DeliveryTotals(
                        impressions=int(row["Impressions"]), spend=float(row["Delivered Flight Revenue Net"])
                    )
                )
        metrics = {key: DeliveryRow(metrics=delivery_totals(values)) for key, values in rows.items()}
        return DeliveryReport(
            rows=metrics,
            totals=delivery_totals([v.metrics for v in metrics.values()]),
            currency=self.config.get("currency", "USD"),
        )

    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        ids: set[str] = set()
        for placement in placed:
            self._require_connection(placement.connection_id)
            ids.update(key for lines in placement.line_items.values() for key in lines)
        if not ids:
            return SnapshotReport(rows={})
        now = datetime.now(UTC)
        vendor = require_vendor(self._vendor, vendor="Triton Digital")
        query = "in:" + ",".join(sorted(ids))
        results = vendor.call("GET", "/metrics/impressions/flights", params={"id": query}).json()["results"]
        rows: dict[str, Snapshot | None] = {}
        for reading in results:
            line_id = str(reading["id"])
            if line_id not in ids:
                continue
            flight = vendor.call("GET", f"/flights/{line_id}").json()
            if flight.get("pricing_model") != "cpm" or flight.get("net_rate") is None:
                rows[line_id] = None
                continue
            impressions = reading["impressions"]
            rows[line_id] = Snapshot(
                as_of=now,
                impressions=impressions,
                spend=impressions * flight["net_rate"] / 1000,
                currency=self.config.get("currency", "USD"),
                pacing_index=reading.get("on_track_indicator"),
                staleness_seconds=0,
            )
        return SnapshotReport(rows=rows)

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return plan_flight_changes(
            placed,
            changes,
            flight_path="/flights",
            active_field="status",
            enabled="active",
            paused="paused",
            volume_field="goal",
            campaign_activation=(f"/campaigns/{placed.order_id}", "status", "approved"),
        )

    def execute_update(self, plan: UpdatePlan) -> Placement:
        if not isinstance(plan, FlightUpdate):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.placed.connection_id)
        return execute_flight_changes(require_vendor(self._vendor, vendor="Triton Digital"), plan, versioned=True)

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
