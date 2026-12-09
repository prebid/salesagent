from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Never, Self, TypeVar

if TYPE_CHECKING:
    from src.core.adapter_delivery import CachedLineItemStats, MediaBuyDeliveryInputs
    from src.core.adapter_product import LegacyProductInputs
    from src.core.schemas import AnyTargeting, Snapshot, Targeting

from adcp.types import BrandReference

# ``LegacyPackage`` from the module that contains only the legacy arm, not the unprefixed
# ``adcp.types.aliases.Package`` this used to read. The two names differ by the word
# ``aliases``: ``adcp.types.aliases.Package`` is the generated package (format_ids,
# format_ids_pending, format_ids_to_provide) while ``adcp.types.Package`` is the canonical one
# without them. See the note in ``src/core/schemas/_base.py``.
from adcp.types.legacy import LegacyPackage as ResponsePackage
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SerializeAsAny, computed_field
from rich.console import Console

from src.adapters.connection_config import ConnectionConfigView, ConnectionReadiness, ManagedConnection
from src.core.adapter_types import (
    Activate,
    AssignmentToTraffic,
    Budget,
    BuyToPlace,
    ConnectionConfig,
    CreativePlan,
    CreativeTrafficFailure,
    CreativeTrafficSuccess,
    NoProductConfig,
    PackageChange,
    Pause,
    Placement,
    Plan,
    PlanRefusal,
    PlatformCreative,
    ProductConfig,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.audit_logger import get_audit_logger
from src.core.enum_helpers import enum_value
from src.core.errors.codes import ErrorCode
from src.core.errors.details import CapabilityRefusalDetails, ErrorProblem, ProblemsDetails
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPCreativeRejectedError,
    AdCPSalesAgentError,
    adcp_error_for,
)
from src.core.resolved_identity import ResolvedIdentity
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    AffectedPackage,
    AssetStatus,
    CheckMediaBuyStatusResponse,
    CreateMediaBuyRequest,
    Format,
    MediaPackage,
    Principal,
    Product,
    PushNotificationConfig,
    ReportingPeriod,
)
from src.core.stored_package import StoredPackage
from src.core.traffic_carrier import (
    AdapterCreativeAsset,
    CreativesByPackage,
    CreativeToTraffic,
    Html5BundleRepresentation,
    MediaRepresentation,
    TrafficSize,
)
from src.core.validation_helpers import package_field_path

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
    requires_inventory_cache: bool = False  # Readiness requires persisted inventory, independently of discovery.
    supports_inventory_profiles: bool = False  # Supports inventory profile configuration
    inventory_entity_label: str = "Items"  # UI label for inventory entities (e.g., "Zones", "Ad Units")

    # Targeting
    supports_custom_targeting: bool = False  # Supports custom key-value targeting
    supports_geo_targeting: bool = True  # Supports geographic targeting

    # Templates offered in product authoring. None permits every template family.
    supported_template_types: tuple[str, ...] | None = None

    # Product configuration
    gam_inventory_product_template: str | None = None  # Form that reads and writes GAM inventory mappings.
    supports_dynamic_products: bool = False  # Supports AI-driven product configuration

    # Pricing (None means all pricing models supported)
    supported_pricing_models: list[str] | None = None

    # Reporting and webhooks
    supports_webhooks: bool = False  # Supports webhook notifications
    supports_gam_advertiser_picker: bool = False
    requires_measurement_provider: bool = True
    uses_synced_gam_orders: bool = False  # Order and line-item status are stored by the GAM order sync.
    supports_gam_reporting: bool = False  # Exposes Google Ad Manager reports in the admin API.
    supports_delivery_simulation: bool = False
    supports_realtime_reporting: bool = False  # Supports real-time delivery reporting

    # Creatives: sync_creatives pushes an approved creative assigned to a booked package
    supports_creative_trafficking: bool = False
    # Creatives: its ad server takes an html5 creative's zip bytes, which core fetches before booking
    uploads_html5_bundles: bool = False


BaseConnectionConfig = ConnectionConfig
BaseProductConfig = ProductConfig


class AdapterCreateRequest(BaseModel):
    """What the create path hands an adapter: the buy to place, not the buyer's request.

    The mirror of ``AdapterCreateResult`` on the way in. A ``CreateMediaBuyRequest`` is
    the ACCEPTED SHAPE OF A REQUEST — it requires ``idempotency_key`` and ``account``
    because a buyer sending one must supply them. An adapter reads neither, and the
    approval executor is not a request at all: it replays a buy the seller already
    accepted, off the row. Handing the DTO to adapters forced that replay to rebuild one
    and to FABRICATE an idempotency key for rows stored before the field was required —
    a value no buyer ever sent, in a field whose whole meaning is "what the buyer sent".

    So this carries exactly what the adapters read, and nothing a buyer must send:

    * ``brand`` — the campaign name every adapter derives, through ``brand_key_parts``.
    * ``po_number`` — the buy's id prefix and the order/campaign name.
    * ``total_budget`` — one number, already summed. ``CreateMediaBuyRequest`` computes
      it from its packages (``get_total_budget``); the replay reads the row's column.
    * ``already_approved`` — the approval executor's replay flag, a declared field
      instead of the ``setattr(request, "_already_approved", True)`` it replaces.
    * ``push_notification_config`` — GAM's webhook target for background order approval.

    A field an adapter does not read does not belong here; ``extra="forbid"`` says so.

    There are exactly TWO sources a carrier is ever built from — a buyer's validated
    request, and the same request as the row persisted it — so there are exactly two
    constructors, both below, and no caller builds one by hand. That is not a style
    preference: the approval replay built its own and silently omitted
    ``push_notification_config``, so a buy approved off the queue never told the buyer
    its order had been approved. Neither constructor NAMES the buyer-supplied fields;
    both read ``_buyer_supplied_fields()``, which is derived from the declared fields.
    A field added to this class therefore reaches both sources with no further edit,
    which is what keeps the two from disagreeing again.
    """

    model_config = ConfigDict(extra="forbid")

    brand: BrandReference | dict[str, Any] | str | None = None
    po_number: str | None = None
    total_budget: Decimal = Decimal(0)
    already_approved: bool = False
    push_notification_config: PushNotificationConfig | None = None

    #: The two fields the SELLER supplies rather than the buyer: ``total_budget`` is
    #: summed by the caller (from the request's packages, or off the row's column), and
    #: ``already_approved`` is the replay flag. Everything else comes from the buyer
    #: under its own name, which is also the key the persisted dump stores it under.
    _SELLER_SUPPLIED: ClassVar[frozenset[str]] = frozenset({"total_budget", "already_approved"})

    @classmethod
    def _buyer_supplied_fields(cls) -> tuple[str, ...]:
        """The declared fields a buyer supplies, in declaration order."""
        return tuple(name for name in cls.model_fields if name not in cls._SELLER_SUPPLIED)

    @classmethod
    def from_buyer_request(cls, req: CreateMediaBuyRequest) -> AdapterCreateRequest:
        """Project a buyer's validated request onto what the adapters read.

        ``already_approved`` is false by definition here: a request arriving from a
        buyer has not been through the approval queue.
        """
        buyer_supplied = {name: getattr(req, name) for name in cls._buyer_supplied_fields()}
        return cls(total_budget=req.get_total_budget(), **buyer_supplied)

    @classmethod
    def from_persisted_request(
        cls,
        raw_request: Mapping[str, Any],
        *,
        total_budget: Decimal,
    ) -> AdapterCreateRequest:
        """Project a PERSISTED request — ``media_buys.raw_request`` — onto the same shape.

        For the approval executor, which replays a buy the seller already accepted. It
        cannot go through ``from_buyer_request``: that takes a ``CreateMediaBuyRequest``,
        and rebuilding the DTO from a row is exactly what forced the executor to
        fabricate an ``idempotency_key`` no buyer ever sent. So the replay reads the dump
        directly — ``raw_request`` is ``CreateMediaBuyRequest.model_dump(mode="json")``
        as ``MediaBuyRepository.create_from_request`` wrote it, so the keys are the
        buyer's field names and each value validates back through this model's own
        annotations.

        ``total_budget`` is passed rather than read from the dump: the row's own budget
        column is the summed figure, and it is what the seller accepted.
        ``already_approved`` is true by definition — this buy came through the queue.
        """
        buyer_supplied = {name: raw_request.get(name) for name in cls._buyer_supplied_fields()}
        return cls(total_budget=total_budget, already_approved=True, **buyer_supplied)


class AdapterCreateResult(BaseModel):
    """What an adapter's ``create_media_buy`` hands back to the tool.

    Read by ``media_buy_create`` after the row is written; the tool builds the buyer's
    ``CreateMediaBuySuccess`` itself from the persisted row. This is never serialized
    to a buyer, so it carries a seller-internal value (the per-package ad-server
    line-item ids) without a wire model having to strip it. It carries exactly what the
    tool reads: a workflow step an adapter opens is tracked by the workflow tables, not
    handed back here.

    ``extra="forbid"`` is what makes "exactly what the tool reads" a check rather than a
    claim: a kwarg no tool reads raises at construction instead of being dropped. One
    adapter kept passing the update response's effective-date field after the carrier
    split precisely because nothing refused it.
    """

    # A carrier, never on the wire: an unknown keyword is a stale field from a deleted
    # carrier version, so it fails at construction instead of being dropped silently.
    model_config = ConfigDict(extra="forbid")

    media_buy_id: str
    packages: list[ResponsePackage]
    creative_deadline: AwareDatetime | None = None
    #: package_id -> ad-server line-item id, persisted as package_config["platform_line_item_id"].
    platform_line_item_ids: dict[str, str] = Field(default_factory=dict)


class AdapterUpdateResult(BaseModel):
    """What an adapter's ``update_media_buy`` hands back to the tool.

    Read by ``media_buy_update`` after the ad server is changed; the tool builds the
    buyer's ``UpdateMediaBuySuccess`` itself from the re-read row. Never serialized to
    a buyer.

    ``extra="forbid"`` for the same reason as ``AdapterCreateResult``.
    """

    # Same reason as AdapterCreateResult: a stale keyword fails loudly.
    model_config = ConfigDict(extra="forbid")

    media_buy_id: str
    affected_packages: list[AffectedPackage]


class CreativeEngineAdapter(ABC):
    """Abstract base class for creative engine adapters."""

    @abstractmethod
    def process_assets(self, media_buy_id: str, assets: list[dict[str, Any]]) -> list[AssetStatus]:
        pass


class AdServerAdapter[ProductConfigT: ProductConfig](ABC):
    """The final adapter contract, with temporary old entrypoints until core's cutover.

    Construction and capability members remain shared with the legacy adapters.
    Only LegacyAdServerAdapter implements the new operations over old methods.
    """

    @abstractmethod
    def sync_catalog(self) -> Iterator[Product]: ...

    @abstractmethod
    def plan(self, buy: BuyToPlace[ProductConfigT]) -> Plan | PlanRefusal: ...

    def planned_line_item_creative_sizes(self, plan: Plan) -> tuple[tuple[str, tuple[TrafficSize, ...]], ...] | None:
        """Return planned line sizes when known; None leaves them unknown."""
        return None

    @abstractmethod
    def execute(self, plan: Plan) -> Placement: ...

    @abstractmethod
    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal: ...

    @abstractmethod
    def execute_update(self, plan: UpdatePlan) -> Placement: ...

    @abstractmethod
    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal: ...

    @abstractmethod
    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]: ...

    @abstractmethod
    def report(self, placed: Placement, period: ReportingPeriod) -> AdapterGetMediaBuyDeliveryResponse:
        """Legacy report shape until reporting's first final-row consumer moves."""
        ...

    @abstractmethod
    def snapshot(self, placed: Sequence[Placement]) -> dict[str, dict[str, Snapshot | None]]:
        """Legacy snapshot shape until snapshot aggregation moves."""
        ...

    key: ClassVar[str] = ""
    aliases: ClassVar[tuple[str, ...]] = ()
    managed_connection: ClassVar[ManagedConnection] = ManagedConnection()
    # Temporary persisted source for core review policy; retire with the legacy columns.
    legacy_review_required_field: ClassVar[str | None] = None

    @classmethod
    def from_connection_config(
        cls, config: ConnectionConfig, *, identity: ResolvedIdentity, advertiser_id: str | None = None
    ) -> Self:
        cls._check_connection_config(config)
        return cls(config, identity.principal, tenant_id=identity.tenant_id, advertiser_id=advertiser_id)

    @classmethod
    def _check_connection_config(cls, config: ConnectionConfig) -> None:
        if cls.connection_config_class is None or not isinstance(config, cls.connection_config_class):
            raise AdCPConfigurationError()

    @classmethod
    def connection_readiness(cls, config: ConnectionConfig) -> ConnectionReadiness:
        cls._check_connection_config(config)
        return ConnectionReadiness()

    @classmethod
    def product_requires_human_review(cls, source: LegacyProductInputs) -> bool:
        """Whether the selected seller product requires approval before booking."""
        return False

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
    connection_config_class: type[BaseConnectionConfig] | None = BaseConnectionConfig

    # Product config schema - override in subclasses (optional)
    product_config_class: type[BaseProductConfig] | None = None
    runtime_product_config_class: ClassVar[type[ProductConfig]] = ProductConfig

    def __init__(
        self,
        config: Mapping[str, Any] | ConnectionConfig,
        principal: Principal,
        creative_engine: CreativeEngineAdapter | None = None,
        tenant_id: str | None = None,
        *,
        advertiser_id: str | None = None,
    ):
        if not tenant_id:
            raise AdCPConfigurationError()
        self.config: Mapping[str, Any] = (
            ConnectionConfigView(config) if isinstance(config, ConnectionConfig) else config
        )
        self.connection_config = self.config.value if isinstance(self.config, ConnectionConfigView) else None
        self.principal = principal
        self.principal_id = principal.principal_id  # For backward compatibility
        self.creative_engine = creative_engine
        self.tenant_id = tenant_id
        self.console = Console()

        # Typed construction binds only the advertiser core selected. Mapping
        # callers retain their existing principal source until their cutover.
        if isinstance(self.config, ConnectionConfigView):
            self.adapter_principal_id = advertiser_id
        elif hasattr(self.__class__, "adapter_name"):
            self.adapter_principal_id = principal.get_adapter_id(self.__class__.adapter_name)
        else:
            self.adapter_principal_id = None

        # Initialize audit logger with adapter name and tenant_id
        adapter_name = getattr(self.__class__, "adapter_name", self.__class__.__name__)
        self.audit_logger = get_audit_logger(adapter_name, tenant_id)

        # Manual approval mode - requires human approval for all operations
        self.manual_approval_required = self.config.get("manual_approval_required", False)
        self.manual_approval_operations = set(
            self.config.get(
                "manual_approval_operations", ["create_media_buy", "update_media_buy", "add_creative_assets"]
            )
        )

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

    def _unsupported_legacy(self) -> Never:
        """Temporary old entrypoints are unavailable on a fully migrated adapter."""
        raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability="legacy_adapter_operation"))

    def _build_package_responses(
        self,
        packages: list[MediaPackage],
        *,
        paused: bool = False,
    ) -> list[ResponsePackage]:
        """Build AdCP-compliant package responses from MediaPackage list.

        Per AdCP spec, CreateMediaBuyResponse.Package requires package_id.
        This builds the list consistently across adapters.

        A package is reported paused when the SELLER holds it or when the BUYER asked
        for it to be created that way. Both are real and neither overrides the other:
        media-buy/package-request.json (AdCP) says ``paused`` asks for a package
        "created in a paused state", and core/package.json says the response reports
        whether the package "is paused by the buyer" — so an adapter that holds every
        package pending approval cannot answer "active" to a buyer who asked for paused,
        and a seller hold is not cancelled by a buyer who did not ask for one.

        This is the one place either answer is formed: every adapter's create path
        returns through here, so threading ``MediaPackage.paused`` to the ad server is
        all that is left per adapter.

        Args:
            packages: List of MediaPackage objects from the request.
            paused: Whether the SELLER holds these packages (e.g. for HITL), regardless
                of what the buyer asked for.

        Returns:
            List of ResponsePackage objects ready for AdapterCreateResult.
        """
        return [ResponsePackage(package_id=package.package_id, paused=paused or package.paused) for package in packages]

    def _build_create_success(
        self,
        media_buy_id: str,
        packages: list[MediaPackage],
        *,
        paused: bool = False,
        creative_deadline_days: int | None = 2,
        package_responses: list[ResponsePackage] | None = None,
        platform_line_item_ids: dict[str, str] | None = None,
    ) -> AdapterCreateResult:
        """Build an AdapterCreateResult with standard fields.

        Constructs the result with media_buy_id, creative_deadline,
        and package responses. If package_responses is not provided, builds them
        from the packages list.

        Takes no request: the result is built from the ad server's own ids, and the
        parameter this used to declare was read by nothing.

        Args:
            media_buy_id: The generated media buy ID.
            packages: List of MediaPackage objects from the request.
            paused: Whether the SELLER holds these packages; the buyer's own
                ``MediaPackage.paused`` ask is honoured either way (see
                :meth:`_build_package_responses`).
            creative_deadline_days: Days from now for creative deadline.
                None means no creative deadline (e.g. GAM sets this explicitly).
            package_responses: Pre-built package responses (overrides packages).
            platform_line_item_ids: package_id -> ad-server line-item id, for adapters
                that create one line item per package.

        Returns:
            AdapterCreateResult.
        """
        if package_responses is None:
            package_responses = self._build_package_responses(packages, paused=paused)
        creative_deadline = (
            datetime.now(UTC) + timedelta(days=creative_deadline_days) if creative_deadline_days is not None else None
        )
        return AdapterCreateResult(
            media_buy_id=media_buy_id,
            creative_deadline=creative_deadline,
            packages=package_responses,
            platform_line_item_ids=platform_line_item_ids or {},
        )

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

    def _validate_targeting(self, targeting_overlay: AnyTargeting) -> list[str]:
        """Return any constraints the adapter cannot apply to this overlay."""
        return []

    def _validate_package_targeting(self, packages: Sequence[MediaPackage]) -> None:
        """Use each adapter's existing checks before either planning or booking."""
        unsupported = [
            feature
            for package in packages
            if package.targeting_overlay
            for feature in self._validate_targeting(package.targeting_overlay)
        ]
        if unsupported:
            raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(rejected_value=unsupported))

    def prepare_booking_products(self, products: Sequence[Product], save_defaults: Callable[[Product], None]) -> None:
        """Prepare the selected products before booking. Most adapters use their stored configuration."""

    def validate_media_buy_request(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime | Literal["asap"],
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> list[ErrorProblem]:
        """Pre-validate a media buy request without creating anything: the one pre-booking seam.

        Called once, before the adapter books anything, on the direct create and on the
        approval replay alike (``_execute_adapter_media_buy_creation``). Override in
        subclasses to add adapter-specific validation.

        *creatives_by_package* maps a package id to the creatives the buy names on it, each as
        core's gate read it for that package. An adapter refuses here a creative it cannot
        traffic on its package, as a problem whose subject is the creative and whose
        ``package_id`` is the package; core builds the error and points it at the request
        (``exceptions.problems_refusal``). An adapter constructs no error for it. A typed
        error (``AdCPSalesAgentError``) the check raises instead is treated by core as a
        refusal before booking all the same: the check writes nothing, so on approval the
        buy stays ``pending_approval``.

        Default implementation validates pricing model compatibility.
        Subclasses can override to add adapter-specific checks (e.g., impressions limits).

        Returns ``ErrorProblem`` rather than strings (salesagent-rys3u.4). An adapter
        CLASSIFIES a constraint violation; it does not describe one. ``ErrorProblem``
        has no free-text field, so the four authored sentences this used to append --
        the last of them a suggestion, the field the epic made a function of the code --
        are not merely deleted but unwritable.

        Returns:
            One problem per violation. Empty list means validation passed.
        """
        self._validate_package_targeting(packages)
        problems: list[ErrorProblem] = []
        supported = self.get_supported_pricing_models()

        if package_pricing_info:
            # Position, not just id: package_field_path builds an INDEXED pointer
            # (packages[0].x), which is the shape the pinned contract grades and the
            # only one that says WHICH package on a multi-package request.
            index_of = {pkg.package_id: i for i, pkg in enumerate(packages)}
            for pkg_id, pricing in package_pricing_info.items():
                pricing_model = pricing.get("pricing_model", "")
                if pricing_model and pricing_model.lower() not in supported:
                    problems.append(
                        ErrorProblem(
                            code=ErrorCode.UNSUPPORTED_FEATURE,
                            subject_type="package",
                            # The old message discarded this, so a buyer with three
                            # packages could not tell which one was refused.
                            subject_id=pkg_id,
                            field=package_field_path("pricing_option_id", index_of.get(pkg_id, 0)),
                            rejected_value=pricing_model,
                            # An ARRAY, which is the pin's canonical accepted_values
                            # (core/error.json details description). It was a joined
                            # string, which a machine has to split on ", ".
                            accepted_values=sorted(m.upper() for m in supported),
                        )
                    )

        return problems

    def create_media_buy(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage | None = None,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> AdapterCreateResult:
        """Creates a new media buy on the ad server from selected packages.

        Args:
            request: The buy to place (never the buyer's DTO — see AdapterCreateRequest)
            packages: Simplified package models for adapter
            start_time: Campaign start time
            end_time: Campaign end time
            package_pricing_info: Optional validated pricing information per package (AdCP PR #88)
                Maps package_id → {pricing_model, rate, currency, is_fixed, bid_price}
            creatives_by_package: The value ``validate_media_buy_request`` was handed, so an
                adapter that sizes its line items from the creatives sizes them from the
                carriers its check planned. ``None`` when the caller names no creatives.

        Returns:
            AdapterCreateResult with the ad server's ids. Failures are raised as
            AdCPSalesAgentError subclasses, never returned.
        """
        self._unsupported_legacy()

    def add_creative_assets(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Adds creative assets to an existing media buy."""
        self._unsupported_legacy()

    def associate_creatives(self, line_item_ids: list[str], platform_creative_ids: list[str]) -> list[dict[str, Any]]:
        """Associate already-uploaded creatives with line items.

        This is used when buyer provides creative_ids in create_media_buy request,
        indicating they've already synced creatives and want them associated immediately.

        Args:
            line_item_ids: Platform-specific line item IDs
            platform_creative_ids: Platform-specific creative IDs (already uploaded via sync_creatives)

        Returns:
            List of association results with status for each combination
            Example: [{"line_item_id": "123", "creative_id": "456", "status": "success"}]
        """
        self._unsupported_legacy()

    def check_media_buy_status(self, media_buy_id: str, today: datetime) -> CheckMediaBuyStatusResponse:
        """Checks the status of a media buy on the ad server."""
        self._unsupported_legacy()

    def get_media_buy_delivery(
        self,
        media_buy_id: str,
        date_range: ReportingPeriod,
        today: datetime,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        """Gets delivery data for a media buy."""
        self._unsupported_legacy()

    def get_packages_snapshot(
        self,
        package_refs: list[tuple[str, str, str | None]],
        *,
        cached_stats: tuple[CachedLineItemStats, ...],
    ) -> dict[str, dict[str, Snapshot | None]]:
        """Get near-real-time delivery snapshots for packages.

        Args:
            package_refs: List of (media_buy_id, package_id, platform_line_item_id) tuples.
                platform_line_item_id may be None if the package was not yet pushed to the platform.

        Returns:
            Nested dict: media_buy_id -> package_id -> Snapshot (or None if unavailable).
            Adapters that do not support snapshots should not override this method.
        """
        raise NotImplementedError("Snapshots not supported by this adapter")

    def update_media_buy(
        self,
        media_buy_id: str,
        action: str,
        package_id: str | None,
        budget: int | float | None,
        today: datetime,
        *,
        packages: Sequence[StoredPackage],
        already_approved: bool = False,
        expected_goal_units: int | None = None,
    ) -> AdapterUpdateResult:
        """Updates a media buy with a specific action.

        *packages* is every package of the buy as the seller stores it, read by the caller
        inside its unit of work: an adapter reads what it needs from them and opens no
        session. The caller writes the seller's own record of the change (the package's
        ``budget`` and ``paused``) once the ad server accepts; an adapter changes only the
        ad server.

        ``expected_goal_units`` carries core's declared quantity; the legacy GAM
        budget writer checks its same-read calculation before mutating the goal.
        Failures are raised as AdCPSalesAgentError subclasses, never returned.
        """
        self._unsupported_legacy()

    def validate_product_config(self, config: dict[str, Any]) -> tuple[bool, str | None]:
        """
        Validate product-specific configuration for this adapter.
        Returns (is_valid, error_message)
        """
        return True, None

    async def get_available_inventory(self) -> dict[str, Any]:
        """
        Fetch available inventory from the ad server for AI-driven configuration.
        Returns a dictionary with:
        - placements: List of available ad placements with their capabilities
        - ad_units: List of ad units/pages where ads can be shown
        - targeting_options: Available targeting dimensions and values
        - creative_specs: Supported creative formats and specifications
        - properties: Any additional properties specific to the ad server

        This is used by the AI product configuration service to understand
        what's available when auto-configuring products.
        """
        # Default implementation returns empty inventory
        return {"placements": [], "ad_units": [], "targeting_options": {}, "creative_specs": [], "properties": {}}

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


def _legacy_packages[P: ProductConfig](buy: BuyToPlace[P]) -> list[MediaPackage]:
    """Project complete values once; never substitute a live product for a snapshot."""
    return [
        MediaPackage(
            package_id=package.package_id,
            product_id=package.product_id,
            name=package.name,
            delivery_type=package.delivery_type.value,
            cpm=_legacy_number(package.unit_cost, field="unit_cost"),
            impressions=package.volume,
            budget=_legacy_number(package.budget, field="budget"),
            format_ids=list(package.format_ids),
            formats_to_provide=list(package.formats_to_provide) or None,
            targeting_overlay=package.targeting_overlay,
            creative_ids=[creative.creative_id for creative in package.creatives] or None,
            paused=package.paused,
        )
        for package in buy.packages
    ]


def _legacy_pricing_info[P: ProductConfig](buy: BuyToPlace[P]) -> dict[str, dict[str, Any]]:
    return {
        package.package_id: {
            "pricing_model": package.pricing.option.pricing_model,
            "rate": getattr(package.pricing.option, "fixed_price", None),
            "currency": package.pricing.option.currency,
            "is_fixed": package.pricing.option.is_fixed,
            "bid_price": _legacy_number(package.pricing.bid_price, field="bid_price")
            if package.pricing.bid_price is not None
            else None,
        }
        for package in buy.packages
    }


def _legacy_creative_inputs(creatives: Sequence[CreativeToTraffic]) -> tuple[tuple[str, bool, str | None], ...]:
    """Bind execution fields intentionally absent from the existing creative's dumps."""
    return tuple(
        (
            creative.creative_id,
            creative.requires_upload,
            sha256(rep.bundle).hexdigest()
            if isinstance(rep := creative.representation, Html5BundleRepresentation) and rep.bundle is not None
            else None,
        )
        for creative in creatives
    )


def buy_creative_execution_inputs[P: ProductConfig](
    buy: BuyToPlace[P],
) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
    return tuple((package.package_id, _legacy_creative_inputs(package.creatives)) for package in buy.packages)


def assignment_creative_execution_inputs(
    assignments: Sequence[AssignmentToTraffic],
) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
    return tuple((assignment.package_id, _legacy_creative_inputs((assignment.creative,))) for assignment in assignments)


class LegacyPlan[P: ProductConfig](Plan):
    buy: BuyToPlace[P]

    @computed_field
    def creative_execution_inputs(self) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
        return buy_creative_execution_inputs(self.buy)


class LegacyPlacement(Placement):
    """Temporary detached old update inputs; repositories persist only Placement mappings.

    B5 reconstructs these from the caller's existing stored-package read. This
    subtype opens no session and does not add legacy snapshot storage to B4.
    """

    packages: tuple[StoredPackage, ...]


class LegacyUpdatePlan(UpdatePlan):
    placed: SerializeAsAny[Placement]
    changes: tuple[PackageChange, ...]


class LegacyCreativePlan(CreativePlan):
    placed: SerializeAsAny[Placement]
    assignments: tuple[AssignmentToTraffic, ...]

    @computed_field
    def creative_execution_inputs(self) -> tuple[tuple[str, tuple[tuple[str, bool, str | None], ...]], ...]:
        return assignment_creative_execution_inputs(self.assignments)


def _legacy_refusal(error: AdCPSalesAgentError[Any]) -> PlanRefusal:
    details = error.details
    problems = details.problems if isinstance(details, ProblemsDetails) else None
    if problems:
        return PlanRefusal(problems=tuple(problems))
    # Adopt only declared ErrorProblem facts. Arbitrary vendor/config detail stays out.
    problem = ErrorProblem.model_validate(details, from_attributes=True) if details is not None else ErrorProblem()
    return PlanRefusal(problems=(problem.model_copy(update={"code": error.error_code, "field": error.field}),))


def _legacy_problem(value: str, *, package_id: str | None = None) -> ErrorProblem:
    return ErrorProblem(
        code=ErrorCode.UNSUPPORTED_FEATURE,
        subject_type="package" if package_id is not None else None,
        subject_id=package_id,
        package_id=package_id,
        rejected_value=value,
    )


def _legacy_checked_plan[P: Plan](plan: Plan, expected: type[P]) -> P:
    if not isinstance(plan, expected):
        raise AdCPConfigurationError(field="plan")
    return plan


def _legacy_number(budget: Decimal, *, field: str) -> int | float:
    """The old numeric boundary accepts floats, but must not round a new value."""
    converted = float(budget) if budget.is_finite() else None
    if converted is None or Decimal(str(converted)) != budget:
        raise AdCPCapabilityNotSupportedError(
            field=field, details=CapabilityRefusalDetails(capability="legacy_numeric_precision")
        )
    return int(budget) if budget == budget.to_integral_value() else converted


def _legacy_stored_packages(placed: LegacyPlacement) -> tuple[StoredPackage, ...]:
    """The placement owns identifiers; the old snapshot supplies pricing/state only."""
    return tuple(
        replace(package, platform_line_item_id=next(iter(placed.line_items[package.package_id]), None))
        for package in placed.packages
    )


def _legacy_created_id(document: Mapping[str, Any], key: str) -> int | str:
    value = document.get(key)
    if not isinstance(value, (str, int)) or isinstance(value, bool) or value == "":
        raise AdCPAdapterError()
    return value


def _legacy_association_ids(
    asset: Mapping[str, Any], line_items: Mapping[str, Sequence[str]] | None
) -> tuple[str, ...]:
    """Use passed mapping IDs on new calls, or the old caller's detached assignment IDs."""
    resolved: list[str] = []
    for assignment in asset.get("package_assignments", ()):
        if isinstance(assignment, Mapping):
            package_id = assignment["package_id"]
            ids = (
                line_items.get(package_id, ()) if line_items is not None else (assignment.get("platform_line_item_id"),)
            )
        else:
            ids = line_items.get(assignment, ()) if line_items is not None else ()
        if not ids or any(identifier is None or identifier == "" for identifier in ids):
            raise AdCPConfigurationError(field="platform_line_item_id")
        resolved.extend(str(identifier) for identifier in ids)
    if not resolved:
        raise AdCPConfigurationError(field="platform_line_item_id")
    return tuple(resolved)


class LegacyAdServerAdapter[P: ProductConfig](AdServerAdapter[P]):
    """RFC #2529's bounded transition over the existing supported operations.

    Existing GAM validation may still read its allowlisted ProductUoW/format
    inputs until A/C remove that reader. This bridge adds no database access or
    client construction. Core retains its old callers until their own cutover.
    """

    runtime_product_config_class: ClassVar[type[ProductConfig]] = NoProductConfig

    # One handler declaration drives support and execution; native adapters replace it.
    update_handlers: ClassVar[Mapping[str, str]] = {
        "pause": "_legacy_pause",
        "budget": "_legacy_change_budget",
        "activate": "_legacy_activate",
    }
    # None means the old operation reads the typed representation itself.
    legacy_media_types: ClassVar[frozenset[str] | None] = None
    legacy_representation_types: ClassVar[tuple[type[BaseModel], ...] | None] = None
    legacy_creative_trackers: ClassVar[bool] = False
    legacy_core_only_changes: ClassVar[bool] = False
    legacy_serving_holds: ClassVar[bool] = False
    legacy_creative_weights: ClassVar[bool] = False
    legacy_creative_reuse: ClassVar[bool] = False
    legacy_requires_line_items: ClassVar[bool] = False

    def _legacy_require_identity(self, advertiser_id: str) -> None:
        # Sandbox plans use the selected account's opaque reference. Only live
        # execution needs the legacy constructor's matching vendor advertiser.
        configured = getattr(self, "advertiser_id", self.adapter_principal_id)
        if configured is None or str(configured) != advertiser_id:
            raise AdCPConfigurationError(field="advertiser_id")

    def sync_catalog(self) -> Iterator[Product]:
        # The old inventory dictionary is not a product catalog.
        self._unsupported_legacy()

    def plan(self, buy: BuyToPlace[P]) -> Plan | PlanRefusal:
        request = AdapterCreateRequest.model_validate(buy, from_attributes=True)
        # MediaPackage has no pacing field; the old default is the only value it can carry.
        unsupported = [
            _legacy_problem("pacing", package_id=package.package_id)
            for package in buy.packages
            if enum_value(package.pacing) != "even"
        ]
        if unsupported:
            return PlanRefusal(problems=tuple(unsupported))
        try:
            problems = self.validate_media_buy_request(
                request,
                _legacy_packages(buy),
                buy.start_time,
                buy.end_time,
                _legacy_pricing_info(buy),
                creatives_by_package={package.package_id: package.creatives for package in buy.packages},
            )
        except AdCPSalesAgentError as error:
            return _legacy_refusal(error)
        return PlanRefusal(problems=tuple(problems)) if problems else LegacyPlan(buy=buy)

    def execute(self, plan: Plan) -> Placement:
        legacy = _legacy_checked_plan(plan, LegacyPlan)
        buy = legacy.buy
        self._legacy_require_identity(buy.advertiser_id)
        request = AdapterCreateRequest.model_validate(buy, from_attributes=True).model_copy(
            update={"already_approved": True}
        )
        start = datetime.now(UTC) if buy.start_time == "asap" else buy.start_time
        result = self.create_media_buy(
            request,
            _legacy_packages(buy),
            start,
            buy.end_time,
            _legacy_pricing_info(buy),
            creatives_by_package={package.package_id: package.creatives for package in buy.packages},
        )
        if not result.media_buy_id or {package.package_id for package in result.packages} != {
            package.package_id for package in buy.packages
        }:
            # A parked/incomplete old operation is not a completed placement.
            raise AdCPAdapterError()
        return LegacyPlacement(
            connection_id=buy.connection_id,
            media_buy_id=buy.media_buy_id,
            advertiser_id=buy.advertiser_id,
            order_id=result.media_buy_id,
            line_items={
                package.package_id: (str(_legacy_created_id(result.platform_line_item_ids, package.package_id)),)
                if package.package_id in result.platform_line_item_ids
                else ()
                for package in buy.packages
            },
            packages=tuple(
                StoredPackage(
                    package_id=package.package_id,
                    platform_line_item_id=result.platform_line_item_ids.get(package.package_id),
                    pricing_model=package.pricing.option.pricing_model,
                    currency=package.pricing.option.currency,
                    paused=package.paused,
                    product_id=package.product_id,
                    budget=_legacy_number(package.budget, field="budget"),
                )
                for package in buy.packages
            ),
        )

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        problems: list[ErrorProblem] = []
        # Live legacy writers have no rollback across several actions. Refuse the
        # whole combination before the first write; Mock's state lives in core's UoW.
        if len(changes) > 1 and not self.legacy_core_only_changes:
            problems.append(_legacy_problem("legacy_atomic_update"))
        if isinstance(placed, LegacyPlacement) and any(isinstance(change, (Pause, Budget)) for change in changes):
            if {package.package_id for package in placed.packages} != set(placed.line_items):
                problems.append(_legacy_problem("legacy_package_snapshot"))
        for change in changes:
            problems.extend(self._legacy_change_problems(placed, change))
        return (
            PlanRefusal(problems=tuple(problems))
            if problems
            else LegacyUpdatePlan(placed=placed, changes=tuple(changes))
        )

    def _legacy_change_problems(self, placed: Placement, change: PackageChange) -> list[ErrorProblem]:
        problems: list[ErrorProblem] = []
        package_id = None if isinstance(change, Activate) else change.package_id
        if change.kind not in self.update_handlers:
            problems.append(_legacy_problem(change.kind, package_id=package_id))
        if package_id is not None and package_id not in placed.line_items:
            problems.append(
                ErrorProblem(code=ErrorCode.PACKAGE_NOT_FOUND, subject_type="package", subject_id=package_id)
            )
        if isinstance(change, (Pause, Budget)) and not isinstance(placed, LegacyPlacement):
            problems.append(_legacy_problem("legacy_package_snapshot", package_id=package_id))
        if isinstance(change, (Pause, Budget)) and any(
            len(line_ids) > 1 for key, line_ids in placed.line_items.items() if package_id is None or key == package_id
        ):
            problems.append(_legacy_problem("legacy_multiple_line_items", package_id=package_id))
        if isinstance(change, Budget):
            try:
                _legacy_number(change.budget, field="budget")
            except AdCPSalesAgentError as error:
                problems.extend(_legacy_refusal(error).problems)
        return problems

    def execute_update(self, plan: UpdatePlan) -> Placement:
        legacy = _legacy_checked_plan(plan, LegacyUpdatePlan)
        self._legacy_require_identity(legacy.placed.advertiser_id)
        # Recheck the whole plan before dispatch, including callers handing us a
        # manually constructed legacy plan rather than the result of plan_update.
        refusal = self.plan_update(legacy.placed, legacy.changes)
        if isinstance(refusal, PlanRefusal):
            raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(problems=list(refusal.problems)))
        for change in legacy.changes:
            getattr(self, self.update_handlers[change.kind])(legacy.placed, change)
        return legacy.placed

    def _legacy_pause(self, placed: LegacyPlacement, change: Pause) -> None:
        action = ("pause_" if change.paused else "resume_") + (
            "package" if change.package_id is not None else "media_buy"
        )
        self.update_media_buy(
            placed.order_id,
            action,
            change.package_id,
            None,
            datetime.now(UTC),
            packages=_legacy_stored_packages(placed),
            already_approved=True,
        )

    def _legacy_change_budget(self, placed: LegacyPlacement, change: Budget) -> None:
        self.update_media_buy(
            placed.order_id,
            "update_package_budget",
            change.package_id,
            _legacy_number(change.budget, field="budget"),
            datetime.now(UTC),
            packages=_legacy_stored_packages(placed),
            already_approved=True,
            expected_goal_units=change.volume,
        )

    def _legacy_change_goal(self, placed: LegacyPlacement, change: Budget) -> None:
        self.update_media_buy(
            placed.order_id,
            "update_package_impressions",
            change.package_id,
            change.volume,
            datetime.now(UTC),
            packages=_legacy_stored_packages(placed),
            already_approved=True,
        )

    def _legacy_activate(self, placed: Placement, change: Activate) -> None:
        # The non-GAM legacy buys need no activation step, as the approval path already declares.
        return None

    def _legacy_core_change(self, placed: Placement, change: PackageChange) -> None:
        # Only Mock declares these: its corresponding state is written by core in one UoW.
        return None

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        problems: list[ErrorProblem] = []
        for assignment in assignments:
            unsupported = (
                assignment.placement_refs
                or len(assignment.platform_creatives) > 1
                or len(placed.line_items.get(assignment.package_id, ())) > 1
                or assignment.weight is not None
                and not assignment.weight.is_integer()
                or not assignment.serving
                and assignment.platform_creatives
                and not self.legacy_serving_holds
                or assignment.weight not in (None, 100)
                and not self.legacy_creative_weights
                or assignment.platform_creatives
                and not self.legacy_creative_reuse
                or self.legacy_requires_line_items
                and not placed.line_items.get(assignment.package_id)
            )
            if self.legacy_media_types is not None:
                rep = assignment.creative.representation
                unsupported = (
                    unsupported
                    or not isinstance(rep, MediaRepresentation)
                    or enum_value(rep.asset_type) not in self.legacy_media_types
                )
                if isinstance(rep, MediaRepresentation) and enum_value(rep.asset_type) == "image":
                    unsupported = unsupported or not assignment.creative.clickthrough_url
            if self.legacy_representation_types is not None:
                unsupported = unsupported or not isinstance(
                    assignment.creative.representation, self.legacy_representation_types
                )
            unsupported = (
                unsupported or bool(assignment.creative.impression_tracker_urls) and not self.legacy_creative_trackers
            )
            if assignment.package_id not in placed.line_items:
                problems.append(
                    ErrorProblem(
                        code=ErrorCode.PACKAGE_NOT_FOUND, subject_type="package", subject_id=assignment.package_id
                    )
                )
            elif unsupported:
                problems.append(_legacy_problem("legacy_creative_assignment", package_id=assignment.package_id))
        return (
            PlanRefusal(problems=tuple(problems))
            if problems
            else LegacyCreativePlan(placed=placed, assignments=tuple(assignments))
        )

    def _legacy_upload_assets(self, placed: Placement, assets: list[AdapterCreativeAsset]) -> list[AssetStatus]:
        return self.add_creative_assets(placed.order_id, assets, datetime.now(UTC))

    def _legacy_set_serving(self, platform_creative_id: str, *, serving: bool) -> None:
        self._unsupported_legacy()

    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        legacy = _legacy_checked_plan(plan, LegacyCreativePlan)
        self._legacy_require_identity(legacy.placed.advertiser_id)
        refusal = self.plan_creatives(legacy.placed, legacy.assignments)
        if isinstance(refusal, PlanRefusal):
            raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(problems=list(refusal.problems)))
        results: list[TraffickedCreative] = []
        outcome: CreativeTrafficSuccess | CreativeTrafficFailure
        for assignment in legacy.assignments:
            try:
                if not assignment.serving:
                    for creative in assignment.platform_creatives:
                        self._legacy_set_serving(creative.platform_creative_id, serving=False)
                    outcome = CreativeTrafficSuccess(platform_creatives=assignment.platform_creatives)
                else:
                    status = next(
                        (
                            status
                            for status in self._legacy_upload_assets(
                                legacy.placed, [_legacy_asset(legacy.placed, assignment)]
                            )
                            if status.creative_id == assignment.creative.creative_id
                        ),
                        None,
                    )
                    if (
                        status is None
                        or status.status not in {"approved", "active"}
                        or not (status.platform_creative_id or assignment.platform_creatives)
                    ):
                        error = (
                            status.error
                            if status is not None and status.error is not None
                            else AdCPCreativeRejectedError()
                            if status is not None and status.status == "rejected"
                            else AdCPAdapterError()
                        )
                        outcome = CreativeTrafficFailure(error=error)
                    else:
                        outcome = CreativeTrafficSuccess(
                            platform_creatives=(PlatformCreative(platform_creative_id=status.platform_creative_id),)
                            if status.platform_creative_id is not None
                            else assignment.platform_creatives,
                            concept_id=status.concept_id,
                            concept_name=status.concept_name,
                            concept_source=status.concept_source,
                        )
            except AdCPSalesAgentError as error:
                outcome = CreativeTrafficFailure(error=error)
            except Exception as error:
                outcome = CreativeTrafficFailure(error=adcp_error_for(error))
            results.append(
                TraffickedCreative(
                    package_id=assignment.package_id, creative_id=assignment.creative.creative_id, outcome=outcome
                )
            )
        return results

    def report(
        self,
        placed: Placement,
        period: ReportingPeriod,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None = None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        if delivery_inputs is None:
            raise AdCPConfigurationError(field="delivery_inputs")
        self._legacy_require_identity(placed.advertiser_id)
        return self.get_media_buy_delivery(placed.order_id, period, datetime.now(UTC), delivery_inputs=delivery_inputs)

    def snapshot(
        self,
        placed: Sequence[Placement],
        *,
        cached_stats: tuple[CachedLineItemStats, ...] | None = None,
    ) -> dict[str, dict[str, Snapshot | None]]:
        if cached_stats is None:
            raise AdCPConfigurationError(field="cached_stats")
        for placement in placed:
            self._legacy_require_identity(placement.advertiser_id)
        if any(len(ids) > 1 for placement in placed for ids in placement.line_items.values()):
            self._unsupported_legacy()
        try:
            return self.get_packages_snapshot(
                [
                    (placement.order_id, package_id, line_id)
                    for placement in placed
                    for package_id, line_ids in placement.line_items.items()
                    for line_id in line_ids or (None,)
                ],
                cached_stats=cached_stats,
            )
        except NotImplementedError:
            self._unsupported_legacy()


def _legacy_asset(placed: Placement, assignment: AssignmentToTraffic) -> AdapterCreativeAsset:
    creative = assignment.creative
    existing = assignment.platform_creatives[0] if assignment.platform_creatives else None
    return AdapterCreativeAsset(
        creative_id=creative.creative_id,
        creative=creative,
        name=creative.creative_id,
        package_assignments=[
            {
                "package_id": assignment.package_id,
                "weight": int(assignment.weight) if assignment.weight is not None else 100,
                "platform_line_item_id": next(iter(placed.line_items[assignment.package_id]), None),
                "creative": creative,
            }
        ],
        platform_creative_id=existing.platform_creative_id if existing else None,
        platform_creative_outdated=existing.outdated if existing else False,
        click_url=creative.clickthrough_url,
    )


def _legacy_media_assets(assets: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The media-only old Kevel/Triton vocabulary, kept inside the bridge."""
    projected: list[dict[str, Any]] = []
    for asset in assets:
        creative = asset.get("creative")
        if not isinstance(creative, CreativeToTraffic):
            projected.append(dict(asset))
            continue
        representation = creative.representation
        if not isinstance(representation, MediaRepresentation):
            raise AdCPCapabilityNotSupportedError(
                details=CapabilityRefusalDetails(capability="legacy_media_representation")
            )
        projected.append(
            {
                **asset,
                "format": enum_value(representation.asset_type),
                "media_url": representation.url,
                "click_url": creative.clickthrough_url,
            }
        )
    return projected
