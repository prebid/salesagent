from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, Self, TypeVar

if TYPE_CHECKING:
    from src.core.audit_logger import AuditLogger
    from src.core.resolved_identity import PublicIdentity
    from src.core.schemas import Snapshot, Targeting

from adcp.types import BrandReference

# ``LegacyPackage`` from the module that contains only the legacy arm, not the unprefixed
# ``adcp.types.aliases.Package`` this used to read. The two names differ by the word
# ``aliases``: ``adcp.types.aliases.Package`` is the generated package (format_ids,
# format_ids_pending, format_ids_to_provide) while ``adcp.types.Package`` is the canonical one
# without them. See the note in ``src/core/schemas/_base.py``.
from adcp.types.legacy import LegacyPackage as ResponsePackage
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from rich.console import Console

from src.core.enum_helpers import enum_value
from src.core.errors.codes import ErrorCode
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import AdServerOperationUnsupported
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    AffectedPackage,
    AssetStatus,
    CheckMediaBuyStatusResponse,
    CreateMediaBuyRequest,
    Format,
    MediaPackage,
    Principal,
    PushNotificationConfig,
    ReportingPeriod,
)
from src.core.stored_package import StoredPackage
from src.core.traffic_carrier import AdapterCreativeAsset, CreativesByPackage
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


class ApprovalAttempt(StrEnum):
    """What one ``approve_order`` attempt got from the ad server.

    The adapter decides which of these its ad server's answer is; the host asks again on
    NOT_YET alone (``order_approval_service.approve_until_ready``).
    """

    APPROVED = "approved"  # The ad server approved the order, or it was already approved
    NOT_YET = "not_yet"  # The ad server may approve it if asked later (GAM: still forecasting, busy)
    REFUSED = "refused"  # The ad server refused it, and asking again will not change that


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
    # Compiles ``targeting_overlay.property_list`` into its own targeting (``property_list_filtering``)
    supports_property_list_filtering: bool = False

    # Product configuration
    supports_dynamic_products: bool = False  # Supports AI-driven product configuration

    # Pricing (None means all pricing models supported)
    supported_pricing_models: list[str] | None = None

    # Reporting and webhooks
    supports_webhooks: bool = False  # Supports webhook notifications
    supports_realtime_reporting: bool = False  # Supports real-time delivery reporting

    # Orders: the ad server approves a booked order (``approve_order``)
    supports_order_approval: bool = False
    # Creatives: sync_creatives pushes an approved creative assigned to a booked package
    supports_creative_trafficking: bool = False
    # Creatives: its ad server takes an html5 creative's zip bytes, which core fetches before booking
    uploads_html5_bundles: bool = False
    # Reporting: answers delivery by country and creative size (``format_delivery``)
    supports_format_delivery_reporting: bool = False
    # Delivery: simulates its buys' delivery in process (the delivery simulator restarts them)
    supports_delivery_simulation: bool = False


class CreativeTrafficker(Protocol):
    """The service that takes creatives onto an ad server's booked orders, and holds them from serving.

    What core calls for creative trafficking (``media_buy_create._creative_trafficker``): an
    adapter that traffics creatives exposes one, whatever class implements it.
    """

    def add_creative_assets(
        self,
        media_buy_id: str,
        assets: list[AdapterCreativeAsset],
        today: datetime,
        placement_targeting_map: dict[str, str] | None = None,
    ) -> list[AssetStatus]: ...

    def set_creative_serving(self, creative_id: str, /, *, serving: bool) -> None: ...


class InventorySync(Protocol):
    """Reads the ad server's inventory and orders into the seller's store, each call as one recorded sync job.

    Each method returns the id of the sync job it recorded, which the caller reads back for the
    job's status and summary. The arguments are keyword-only, so a limit cannot reach another
    parameter. The methods mirror the calls the sync API makes; their data waits for the generic
    inventory models of the products-and-inventory step.
    """

    def full(self) -> str:
        """The inventory and the orders."""
        ...

    def inventory(self) -> str:
        """The inventory: ad units, placements, labels, custom targeting keys, audience segments."""
        ...

    def selective(
        self, *, kinds: Sequence[str], custom_targeting_limit: int, audience_segment_limit: int | None
    ) -> str:
        """Only the inventory *kinds* named, each fetched in full up to its limit.

        The only sync that fetches custom targeting values or bounds audience segments, so the only
        one that takes the limits.
        """
        ...

    def orders(self, *, triggered_by: str, triggered_by_id: str) -> str:
        """The orders and their line items; the job records who asked (*triggered_by*, *triggered_by_id*)."""
        ...


class ConnectionSummary(BaseModel):
    """What an operator sees of a seller's connection to its ad server, whatever the ad server.

    Read off the settings (``AdapterSettings.connection_summary``), so a page or a script shows
    the connection and how the seller signs in without asking which ad server it is.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: What the seller's connection reaches on the ad server (GAM: the network code), or ``None`` for none.
    network_id: str | None = None
    #: How the seller signs in to it, or ``None`` when no credential is stored.
    sign_in_method: Literal["oauth", "service_account"] | None = None

    @property
    def signs_in_with_oauth(self) -> bool:
        """Whether the seller signs in with a user's OAuth refresh token, which the platform's OAuth client issued."""
        return self.sign_in_method == "oauth"


class AxeKeys(BaseModel):
    """The custom-targeting keys that carry AXE audience segments on the seller's ad server.

    AXE segment targeting is AdCP's (``targeting_overlay.axe_include_segment`` and its siblings);
    each key is ``None`` until the seller sets it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    include: str | None = None
    exclude: str | None = None
    macro: str | None = None


class AdapterSettings(BaseModel):
    """What every adapter's settings hold: the base of each module's ``Settings``.

    A tenant's ``adapter_config`` record stores the settings as one document, which the adapter
    factory reads with the module's ``Settings`` (docs/design/ad-server-boundary.md, "Adapters and
    their settings"). Each module adds its own fields; ``extra="forbid"`` refuses a key the
    adapter does not declare.
    """

    # validate_assignment: a writer changes a field by assigning it, and the value is checked.
    # A validated instance is a fresh copy: the record may hold the caller's object, so the settings
    # read back from it, and the adapter built from them, never share it with the caller.
    model_config = ConfigDict(extra="forbid", validate_assignment=True, revalidate_instances="always")

    #: The names an operator page or API posts this adapter's settings under, with the setting each
    #: one is (``src/core/posted_settings``); a setting posted under its own name needs no entry. The
    #: first name a setting has here is the one an answer uses.
    POSTED_NAMES: ClassVar[Mapping[str, str]] = {}
    #: The name this adapter's OAuth token is posted under: posted blank or null, it removes the stored
    #: token alone. ``None``: the adapter holds no OAuth token.
    POSTED_OAUTH_TOKEN: ClassVar[str | None] = None
    #: The name an answer gives the connection's network id (``connection_summary().network_id``).
    POSTED_NETWORK_ID: ClassVar[str | None] = None
    #: The settings an operator clears to set the connection up again (the settings page's ``edit_config``).
    RECONFIGURED_BY_CLEARING: ClassVar[tuple[str, ...]] = ()

    manual_approval_required: bool = Field(
        default=False,
        description="Require human approval for operations like create_media_buy",
    )
    manual_approval_operations: list[str] = Field(
        default_factory=lambda: ["create_media_buy", "update_media_buy", "add_creative_assets"],
        description="The operations manual approval covers",
    )

    def connection_summary(self) -> ConnectionSummary:
        """What an operator page or script shows of the connection these settings make.

        An adapter that connects to nothing answers with nothing set.
        """
        return ConnectionSummary()

    def axe_keys(self) -> AxeKeys:
        """The AXE segment keys these settings hold; an adapter that holds none answers none set."""
        return AxeKeys()

    def is_configured(self) -> bool:
        """Whether these settings hold every value the adapter's operations need.

        The one readiness answer: the landing page, the setup checklist and every operator path
        that reaches the ad server ask it (``configured_connections``). An adapter that needs no
        value is configured.
        """
        return True

    def without_oauth(self) -> Self:
        """These settings with no OAuth token. An adapter that holds none answers itself."""
        return self

    def supported_currencies(self) -> frozenset[str] | None:
        """The currencies a buy on this ad server may be in; ``None`` accepts any currency."""
        return None


class BaseProductConfig(BaseModel):
    """Base schema for product-level adapter configuration."""

    model_config = ConfigDict(extra="forbid")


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


class Advertiser(BaseModel):
    """An advertiser the ad server holds, as the principal form offers it for a buyer's registration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    type: str


class ProductCustomTargeting(BaseModel):
    """A product's custom targeting as its ad server reads it (``AdServerAdapter.read_custom_targeting``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The document ``implementation_config["custom_targeting_keys"]`` stores, in the form the
    #: ad server writes it, which the product form's targeting widget edits.
    stored: dict[str, Any]
    #: The ``custom_key`` inventory ids it maps to, each once; none when it targets nothing.
    inventory_ids: tuple[str, ...]


class FormatDelivery(BaseModel):
    """Delivery of one creative size in one country over a period, as the ad server reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country_code: str | None
    creative_size: str | None
    impressions: int
    clicks: int
    revenue_micros: float


class CreativeEngineAdapter(ABC):
    """Abstract base class for creative engine adapters."""

    @abstractmethod
    def process_assets(self, media_buy_id: str, assets: list[dict[str, Any]]) -> list[AssetStatus]:
        pass


class AdServerAdapter[SettingsT: AdapterSettings](ABC):
    """Abstract base class for ad server adapters, generic in the module's ``Settings``.

    Every adapter is built as ``Adapter(settings, identity)`` (docs/design/ad-server-boundary.md,
    "Adapters and their settings"): its typed settings, and the caller it acts for, a buyer or
    the seller itself (``seller_identity``). An adapter serves one identity for one call, and
    reads the caller's registration with it (the principal's ``platform_mappings`` entry under
    the module's ``ID``) when an operation needs it, never in the constructor.
    """

    # Default advertising channels supported by this adapter
    # Subclasses should override with their supported channels
    default_channels: list[str] = []

    # Default delivery measurement provider for products created by this adapter.
    # Per AdCP spec, delivery_measurement is REQUIRED on all products.
    # Subclasses should override with their specific measurement provider.
    default_delivery_measurement: dict[str, str] = {"provider": "publisher"}

    # Adapter capabilities - override in subclasses
    capabilities: AdapterCapabilities = AdapterCapabilities()

    # Product config schema - override in subclasses (optional)
    product_config_class: type[BaseProductConfig] | None = None

    #: Tags each audit row with the adapter's ``ID``; each adapter builds its own.
    audit_logger: AuditLogger

    def __init__(self, settings: SettingsT, identity: PublicIdentity):
        """*identity* is the buyer the adapter acts for, or the seller itself with no buyer
        (``seller_identity``), for operator work."""
        self.settings = settings
        self.identity = identity
        self.principal: Principal | None = identity.principal
        self.principal_id = identity.principal_id
        self.tenant_id = identity.tenant_id
        # What AI the seller configured, for the order name's ``{auto_name}``.
        self._tenant_ai_config = identity.tenant.ai_config
        self.console = Console()

        # Manual approval mode - requires human approval for the operations it covers
        self.manual_approval_required = settings.manual_approval_required
        self.manual_approval_operations = set(settings.manual_approval_operations)

    # ------------------------------------------------------------------
    # Operator work: what the seller asks its ad server for, acting for no buyer. An adapter
    # that does not do one refuses it (``AdServerOperationUnsupported``). A job across tenants
    # selects its sellers by the operation's capability first: ``supports_inventory_sync`` for
    # ``inventory_sync``, ``supports_format_delivery_reporting`` for ``format_delivery``; the buy's
    # approval asks ``supports_order_approval`` before ``approve_order``. A page asks for
    # ``list_advertisers`` or ``approve_order`` directly, and answers the refusal.
    # ------------------------------------------------------------------

    def list_advertisers(
        self, *, search_query: str | None = None, limit: int = 500, fetch_all: bool = False
    ) -> list[Advertiser]:
        """The advertisers the ad server holds, for a principal's registration; by name.

        Raises:
            AdServerOperationUnsupported: The adapter holds no advertisers.
        """
        raise AdServerOperationUnsupported(f"Tenant {self.tenant_id}: {type(self).__module__} lists no advertisers")

    def approve_order(self, order_id: str) -> ApprovalAttempt:
        """Ask the ad server once to approve the booked order *order_id*; what it answered (``supports_order_approval``).

        The host asks again on NOT_YET (``order_approval_service.approve_until_ready``).

        Raises:
            AdServerOperationUnsupported: The adapter approves no orders.
        """
        raise AdServerOperationUnsupported(f"Tenant {self.tenant_id}: {type(self).__module__} approves no orders")

    @property
    def creative_trafficker(self) -> CreativeTrafficker:
        """The service that takes creatives onto this ad server's booked orders (``supports_creative_trafficking``).

        Raises:
            AdServerOperationUnsupported: The adapter traffics no creatives.
            AdCPConfigurationError: The ad server takes creatives, but this adapter cannot
                upload them (GAM acting for a caller with no advertiser).
        """
        raise AdServerOperationUnsupported(f"Tenant {self.tenant_id}: {type(self).__module__} traffics no creatives")

    def format_delivery(self, start: datetime, end: datetime) -> list[FormatDelivery]:
        """Delivery by country and creative size from *start* to *end* (``supports_format_delivery_reporting``).

        Raises:
            AdServerOperationUnsupported: The adapter does not report it.
        """
        raise AdServerOperationUnsupported(
            f"Tenant {self.tenant_id}: {type(self).__module__} reports no format delivery"
        )

    @property
    def inventory_sync(self) -> InventorySync:
        """The ad server's inventory sync (``supports_inventory_sync``), built from this adapter's parts.

        Raises:
            AdServerOperationUnsupported: The adapter syncs no inventory.
        """
        raise AdServerOperationUnsupported(f"Tenant {self.tenant_id}: {type(self).__module__} syncs no inventory")

    @property
    def buyer(self) -> Principal:
        """The buyer this adapter acts for, whose registration with the ad server it reads.

        Raises:
            AdCPConfigurationError: The adapter acts for the seller itself, with no buyer
                (``field="principal"``): work for a buyer cannot run on it.
        """
        if self.principal is None:
            raise AdCPConfigurationError(field="principal")
        return self.principal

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
        adapter CLASS alone, off each of the seller's connections (salesagent-r9rf,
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

    def validate_media_buy_request(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage,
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

    @abstractmethod
    def create_media_buy(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage | None = None,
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
        pass

    @abstractmethod
    def add_creative_assets(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Adds creative assets to an existing media buy."""
        pass

    @abstractmethod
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
        pass

    @abstractmethod
    def check_media_buy_status(self, media_buy_id: str, today: datetime) -> CheckMediaBuyStatusResponse:
        """Checks the status of a media buy on the ad server."""
        pass

    @abstractmethod
    def get_media_buy_delivery(
        self, media_buy_id: str, date_range: ReportingPeriod, today: datetime
    ) -> AdapterGetMediaBuyDeliveryResponse:
        """Gets delivery data for a media buy."""
        pass

    def get_packages_snapshot(
        self, package_refs: list[tuple[str, str, str | None]]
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

    @abstractmethod
    def update_media_buy(
        self,
        media_buy_id: str,
        action: str,
        package_id: str | None,
        budget: int | None,
        today: datetime,
        *,
        packages: Sequence[StoredPackage],
    ) -> AdapterUpdateResult:
        """Updates a media buy with a specific action.

        *packages* is every package of the buy as the seller stores it, read by the caller
        inside its unit of work: an adapter reads what it needs from them and opens no
        session. The caller writes the seller's own record of the change (the package's
        ``budget`` and ``paused``) once the ad server accepts; an adapter changes only the
        ad server.

        Failures are raised as AdCPSalesAgentError subclasses, never returned.
        """
        pass

    # ------------------------------------------------------------------
    # Product configuration: what a product's ``implementation_config`` holds for this ad server.
    # Untyped JSON until the products-and-inventory step types it (docs/design/ad-server-boundary.md,
    # "Typed product configuration"); until then the adapter answers about the document.
    # ------------------------------------------------------------------

    @classmethod
    def default_product_config(
        cls,
        delivery_type: str,
        formats: Sequence[object] | None = None,
        *,
        format_options: Iterable[object] | None = None,
    ) -> dict[str, Any] | None:
        """The ``implementation_config`` a product with none of its own starts with on this ad server.

        *delivery_type* is ``"guaranteed"`` or ``"non_guaranteed"``; *formats* and
        *format_options* are the product's two format arms. ``None``: this ad server needs none.
        """
        return None

    @classmethod
    def creative_slot_sizes(
        cls, formats: Iterable[object] | None, format_options: Iterable[object] | None
    ) -> list[tuple[int, int]]:
        """The distinct creative slots, as ``(width, height)``, a product's two format arms take on this ad server.

        The sizes its delivery reporting names a product's creatives by (``format_delivery``),
        which the dynamic pricing matches its metrics on. By default the fixed sizes the
        declarations state (``format_slots.product_slot_sizes``); an ad server with slots of its
        own answers them.
        """
        from src.core.format_slots import product_slot_sizes

        return product_slot_sizes(formats, format_options)

    @classmethod
    def validate_product_config(cls, config: dict[str, Any]) -> tuple[bool, str | None]:
        """Whether this ad server can book a product configured with *config*, and why not.

        Asked of every product in a buy before it is booked. Returns (is_valid, error_message).
        """
        return True, None

    @classmethod
    def read_custom_targeting(cls, stored: object) -> ProductCustomTargeting:
        """A product's stored custom targeting (``implementation_config["custom_targeting_keys"]``), as this ad server reads it.

        Raises:
            pydantic.ValidationError: The ad server cannot take *stored*.
            AdServerOperationUnsupported: The ad server takes no custom targeting.
        """
        raise AdServerOperationUnsupported(f"{cls.__module__} takes no custom targeting")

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
        is a pseudo-URL (``<adapter>://<tenant_id>``) with no host to dial, and its id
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
        not of a configured connection: the discovery paths read the adapter CLASS off the
        seller's connections (``adapter_factory.seller_connections``) and have no Principal to
        construct one with.

        Args:
            tenant_id: the seller whose catalogue this is; it names the ``agent_url``.

        Returns:
            The adapter's formats, each with ``canonical.kind`` set (empty by default).
        """
        return []


class AdapterModule[ModuleSettingsT: AdapterSettings](Protocol):
    """What an adapter module exposes: the interface every package under ``src/adapters/`` satisfies.

    An adapter is a module (``src.adapters.gam``, ``src.adapters.mock``), not a class. ``ID`` is
    the module constant a record stores and the registry keys by; ``Adapter`` and ``Settings``
    carry the same names in every module. The registry (``src.adapters.ADAPTERS``) is typed by
    this protocol, so mypy checks each module against it, and the protocol is generic in the
    module's ``Settings``, so ``connection.settings_of(gam)`` is a ``gam.Settings``. The interface
    grows one concern at a time (docs/design/ad-server-boundary.md, "An adapter is a module").
    """

    @property
    def ID(self) -> str: ...  # noqa: N802 -- the module constant's name

    @property
    def Adapter(self) -> type[AdServerAdapter[ModuleSettingsT]]: ...  # noqa: N802 -- the module's class

    @property
    def Settings(self) -> type[ModuleSettingsT]: ...  # noqa: N802 -- the module's class
