from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

if TYPE_CHECKING:
    from src.core.schemas import Targeting

from adcp.types import BrandReference
from pydantic import BaseModel, ConfigDict, ValidationError
from rich.console import Console

from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CatalogEntry,
    ConnectionConfig,
    CreativePlan,
    DeliveryReport,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    ProductConfig,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.enum_helpers import enum_value
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas import (
    AssetStatus,
    CreateMediaBuyRequest,
    Format,
    Principal,
    ReportingPeriod,
)
from src.core.traffic_carrier import CreativesByPackage as CreativesByPackage

# Return type of AdServerAdapter._require_config — preserves the caller's value type.
_ConfigT = TypeVar("_ConfigT")


@dataclass
class TargetingCapabilities:
    """Targeting capabilities supported by an adapter.

    Maps to AdCP GetAdcpCapabilitiesResponse.media_buy.execution.targeting structure.
    """

    # Geographic targeting
    geo_countries: bool = False
    geo_regions: bool = False

    # Metro/DMA targeting
    nielsen_dma: bool = False  # US Nielsen DMAs
    eurostat_nuts2: bool = False  # EU NUTS2 regions
    uk_itl1: bool = False  # UK ITL1 regions
    uk_itl2: bool = False  # UK ITL2 regions

    # Postal code targeting
    us_zip: bool = False
    us_zip_plus_four: bool = False
    ca_fsa: bool = False  # Canadian FSA
    ca_full: bool = False  # Full Canadian postal code
    gb_outward: bool = False  # UK outward code (first part)
    gb_full: bool = False  # Full UK postcode
    de_plz: bool = False  # German PLZ
    ch_plz: bool = False  # Swiss PLZ
    at_plz: bool = False  # Austrian PLZ
    fr_code_postal: bool = False  # French postal code
    au_postcode: bool = False  # Australian postcode

    # Maps from AdCP enum value → dataclass field name.
    _METRO_FIELDS: ClassVar[tuple[str, ...]] = (
        "nielsen_dma",
        "eurostat_nuts2",
        "uk_itl1",
        "uk_itl2",
    )
    _POSTAL_FIELDS: ClassVar[tuple[str, ...]] = (
        "us_zip",
        "us_zip_plus_four",
        "gb_outward",
        "gb_full",
        "ca_fsa",
        "ca_full",
        "de_plz",
        "ch_plz",
        "at_plz",
        "fr_code_postal",
        "au_postcode",
    )

    def validate_geo_systems(self, targeting: Targeting) -> list[str]:
        """Validate that targeting geo systems are supported by this adapter.

        Checks both include and exclude fields for geo_metros and geo_postal_areas.
        Returns list of errors naming the unsupported system and supported alternatives.
        """
        errors: list[str] = []

        # Collect all metro items from include + exclude
        metros: list[Any] = []
        if targeting.geo_metros:
            metros.extend(targeting.geo_metros)
        if targeting.geo_metros_exclude:
            metros.extend(targeting.geo_metros_exclude)

        if metros:
            supported = [f for f in self._METRO_FIELDS if getattr(self, f)]
            for metro in metros:
                system = enum_value(metro.system)
                if not getattr(self, system, False):
                    alt = ", ".join(supported) if supported else "none"
                    errors.append(f"Unsupported metro system '{system}'. This adapter supports: {alt}")

        # Collect all postal items from include + exclude
        postals: list[Any] = []
        if targeting.geo_postal_areas:
            postals.extend(targeting.geo_postal_areas)
        if targeting.geo_postal_areas_exclude:
            postals.extend(targeting.geo_postal_areas_exclude)

        if postals:
            supported = [f for f in self._POSTAL_FIELDS if getattr(self, f)]
            for area in postals:
                system = enum_value(area.system)
                if not getattr(self, system, False):
                    alt = ", ".join(supported) if supported else "none"
                    errors.append(f"Unsupported postal system '{system}'. This adapter supports: {alt}")

        return errors


@dataclass
class AdapterCapabilities:
    """UI and feature capabilities declared by an adapter.

    Controls which UI sections are shown and what features are available.
    Used by admin UI to show/hide relevant configuration sections.
    """

    # Inventory management
    supports_inventory_sync: bool = False  # Can sync inventory from ad server
    supports_inventory_profiles: bool = False  # Supports inventory profile configuration
    inventory_entity_label: str = "Items"  # UI label for inventory entities (e.g., "Zones", "Ad Units")

    # Targeting
    supports_custom_targeting: bool = False  # Supports custom key-value targeting
    supports_geo_targeting: bool = True  # Supports geographic targeting

    # Product configuration
    supports_dynamic_products: bool = False  # Supports AI-driven product configuration

    # Pricing (None means all pricing models supported)
    supported_pricing_models: list[str] | None = None

    # Reporting and webhooks
    supports_webhooks: bool = False  # Supports webhook notifications
    supports_realtime_reporting: bool = False  # Supports real-time delivery reporting

    # Creatives: sync_creatives pushes an approved creative assigned to a booked package
    supports_creative_trafficking: bool = False
    # Creatives: its ad server takes an html5 creative's zip bytes, which core fetches before booking
    uploads_html5_bundles: bool = False


class BaseConnectionConfig(ConnectionConfig):
    """Base schema for adapter connection configuration."""

    model_config = ConfigDict(extra="forbid")


class BaseProductConfig(ProductConfig):
    """Base schema for product-level adapter configuration."""

    model_config = ConfigDict(extra="forbid")


class AdapterCreateRequest(BaseModel):
    """Seller booking facts shared by immediate creation and approval replay.

    The seller uses these fields to construct each connection's BuyToPlace.
    Approval state and notification endpoints belong to the seller workflow.
    """

    model_config = ConfigDict(extra="forbid")

    brand: BrandReference | dict[str, Any] | str | None = None
    po_number: str | None = None
    total_budget: Decimal = Decimal(0)
    _SELLER_SUPPLIED: ClassVar[frozenset[str]] = frozenset({"total_budget"})

    @classmethod
    def _buyer_supplied_fields(cls) -> tuple[str, ...]:
        """The declared fields a buyer supplies, in declaration order."""
        return tuple(name for name in cls.model_fields if name not in cls._SELLER_SUPPLIED)

    @classmethod
    def from_buyer_request(cls, req: CreateMediaBuyRequest) -> AdapterCreateRequest:
        """Read the buy terms from the validated request."""
        buyer_supplied = {name: getattr(req, name) for name in cls._buyer_supplied_fields()}
        return cls(total_budget=req.get_total_budget(), **buyer_supplied)

    @classmethod
    def from_persisted_request(
        cls,
        raw_request: Mapping[str, Any],
        *,
        total_budget: Decimal,
    ) -> AdapterCreateRequest:
        """Read the accepted terms and the persisted total for approval replay."""
        buyer_supplied = {name: raw_request.get(name) for name in cls._buyer_supplied_fields()}
        return cls(total_budget=total_budget, **buyer_supplied)


class CreativeEngineAdapter(ABC):
    """Abstract base class for creative engine adapters."""

    @abstractmethod
    def process_assets(self, media_buy_id: str, assets: list[dict[str, Any]]) -> list[AssetStatus]:
        pass


class AdServerAdapter[ProductConfigT: ProductConfig](ABC):
    """The RFC #2529 contract; the caller has already resolved seller approval."""

    @abstractmethod
    def sync_catalog(self) -> Iterator[CatalogEntry]:
        """Read the connection's catalog without writing seller state."""
        raise NotImplementedError

    @abstractmethod
    def plan(self, buy: BuyToPlace[ProductConfigT]) -> Plan | PlanRefusal:
        """Resolve every booking decision before the first vendor side effect."""
        raise NotImplementedError

    @abstractmethod
    def execute(self, plan: Plan) -> Placement:
        """Execute a fully validated booking and return its actual identifiers."""
        raise NotImplementedError

    @abstractmethod
    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        """Plan resulting package values, including the seller's Activate intent."""
        raise NotImplementedError

    @abstractmethod
    def execute_update(self, plan: UpdatePlan) -> Placement:
        """Apply the complete update atomically, retaining undo until seller commit."""
        raise NotImplementedError

    @abstractmethod
    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        """Validate complete creative and review-hold intents before traffic writes."""
        raise NotImplementedError

    @abstractmethod
    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        """Reconcile each assignment and report its typed individual outcome."""
        raise NotImplementedError

    @abstractmethod
    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        """Report by the vendor identifiers that the placement actually owns."""
        raise NotImplementedError

    @abstractmethod
    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        """Read current vendor state without opening a seller database scope."""
        raise NotImplementedError

    # Bound by the sole registry factory before an operation can run.
    connection_id: str

    def _require_connection(self, connection_id: str) -> None:
        if connection_id != self.connection_id:
            raise AdCPConfigurationError(field="connection_id")

    # Default advertising channels supported by this adapter
    # Subclasses should override with their supported channels
    default_channels: list[str] = []

    # Default delivery measurement provider for products created by this adapter.
    # Per AdCP spec, delivery_measurement is REQUIRED on all products.
    # Subclasses should override with their specific measurement provider.
    default_delivery_measurement: dict[str, str] = {"provider": "publisher"}

    # Adapter capabilities - override in subclasses
    capabilities: AdapterCapabilities = AdapterCapabilities()

    # Connection config schema - override in subclasses
    adapter_name: str
    connection_config_class: type[ConnectionConfig] | None = None

    # Product config schema - override in subclasses (optional)
    product_config_class: type[ProductConfig] | None = None

    def __init__(
        self,
        config: dict[str, Any],
        principal: Principal,
        creative_engine: CreativeEngineAdapter | None = None,
        tenant_id: str | None = None,
    ):
        if not tenant_id:
            raise AdCPConfigurationError()
        self.config = config
        self.principal = principal
        self.principal_id = principal.principal_id  # For backward compatibility
        self.creative_engine = creative_engine
        self.tenant_id = tenant_id
        self.console = Console()

        # Set adapter_principal_id after initialization when adapter_name is available
        if hasattr(self.__class__, "adapter_name"):
            self.adapter_principal_id = principal.get_adapter_id(self.__class__.adapter_name)
        else:
            self.adapter_principal_id = None

    def _require_config(self, value: _ConfigT | None, *, field: str) -> _ConfigT:
        """Return ``value`` when present; otherwise raise ``AdCPConfigurationError``.

        Centralizes the adapter-``__init__`` "required config value is absent"
        guard so every adapter raises the same exception type with the missing
        ``field`` attached to the error. The class, the code and ``field`` are the
        whole diagnosis; no sentence is authored here.

        Returns the value with ``None`` stripped from its type, so callers can
        rebind (``self.x = self._require_config(self.x, ...)``) to narrow the
        attribute for downstream use.
        """
        if value:
            return value
        raise AdCPConfigurationError(field=field)

    def log(self, message: str):
        """Log a message to the adapter console."""
        self.console.print(message)

    @staticmethod
    def get_supported_pricing_models() -> set[str]:
        """Return set of pricing models this adapter supports (AdCP PR #88).

        Default implementation supports only CPM. Override in subclasses.
        Staticmethod: no per-principal state, so it can be resolved from the
        adapter CLASS alone via get_adapter_class_for_tenant() (salesagent-r9rf,
        same INV-4 pattern as get_targeting_capabilities(), salesagent-dn2s) —
        capability data must not require a resolved Principal to read.

        Returns:
            Set of pricing model strings: {"cpm", "cpcv", "cpp", "cpc", "cpv", "flat_rate"}
        """
        return {"cpm"}

    @staticmethod
    def get_targeting_capabilities() -> TargetingCapabilities:
        """Return targeting capabilities this adapter supports.

        Default implementation returns minimal capabilities (geo country only).
        Override in subclasses with actual adapter capabilities.

        A ``@staticmethod`` (not an instance method) because capability
        discovery (get_adcp_capabilities) must read this off the adapter
        CLASS, tenant-only, without ever constructing a Principal-bound
        adapter instance (some adapters require principal-bound config in
        ``__init__`` and would crash for a synthetic Principal — see
        salesagent-dn2s). Keeping this a staticmethod makes
        instance-independence a structural fact instead of an unenforced
        convention: any future override that needs ``self`` (e.g. to read
        adapter config) MUST stop being a plain override of this signature,
        which forces a deliberate decision instead of a silent crash.

        Returns:
            TargetingCapabilities describing what targeting is supported
        """
        return TargetingCapabilities(geo_countries=True)

    @classmethod
    def validate_product_config(cls, config: dict[str, Any]) -> tuple[bool, str | None]:
        """Use the registered declaration for operator configuration validation."""
        if cls.product_config_class is None:
            raise AdCPConfigurationError(field="product_config")
        try:
            cls.product_config_class.model_validate(config)
        except ValidationError as fault:
            return False, str(fault)
        return True, None

    @classmethod
    def creative_formats(cls, tenant_id: str) -> list[Format]:
        """The creative formats this adapter serves itself, as a creative agent.

        Override in adapters that act as both sales and creative agents. Whatever this
        answers is the tenant's catalogue for those formats on EVERY path --
        ``list_creative_formats`` lists it when a product declares it and ``sync_creatives``
        resolves against it, both reading it through ``adapter_served_creative_formats``, so the two cannot
        disagree about a format one of them serves. These formats are NOT in
        ``CreativeAgentRegistry``: that answers for the agents it DIALS, and the point of
        an adapter-served format is that there is nothing to dial.

        EVERY FORMAT MUST CARRY ``canonical``, and that is the whole reason this returns
        models rather than the dicts it used to. An adapter-served format's ``agent_url``
        is a pseudo-URL (``broadstreet://<tenant_id>``) with no host to dial, and its id
        is outside ``registries/v1-canonical-mapping.json``, so step 1 of the projection
        order in ``core/format-id.json`` -- the format's own
        ``CanonicalProjectionReference``, whose ``kind`` is required once declared -- is
        the ONLY route by which a creative naming it can be given a ``format_kind``. A
        format served without one cannot be synced at all: ``creative_identity_of``
        refuses the reference and the creative comes back ``failed``. The declaring party
        for a format nothing can fetch is the adapter, locally, with no network call.

        A format whose canonical kind the adapter cannot name must not be served. Guessing
        one fabricates the identity every comparison downstream keys on.

        A CLASSMETHOD because the catalogue is a property of the adapter and the tenant,
        not of a configured connection: the discovery paths resolve the adapter CLASS for
        a tenant (``get_adapter_class_for_tenant``) and have no Principal to construct one
        with.

        Args:
            tenant_id: the seller whose catalogue this is; it names the ``agent_url``.

        Returns:
            The adapter's formats, each with ``canonical.kind`` set (empty by default).
        """
        return []
