"""Database-free values shared by core and ad-server adapters (RFC #2529 §3).

These are internal execution values. Buyer schemas and creative representations
remain owned by their existing modules; controllers and repositories build these
values before handing them to the adapter contract.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from adcp.types import BrandReference as LibraryBrandReference
from adcp.types.base import AdCPBaseModel as LibraryAdCPBaseModel
from adcp.types.domains.core.format_id import FormatReferenceStructuredObject as LibraryFormatId
from adcp.types.domains.core.package_format_snapshot import PackageFormatSnapshot as LibraryPackageFormatSnapshot
from adcp.types.domains.core.placement_ref import PlacementReference as LibraryPlacementReference
from adcp.types.domains.enums.delivery_type import DeliveryType as LibraryDeliveryType
from adcp.types.domains.enums.pacing import Pacing as LibraryPacing
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    InstanceOf,
    SerializeAsAny,
    field_validator,
    model_validator,
)

from src.core.adapter_product import ProductAuthoringInputs
from src.core.errors.details import ErrorProblem
from src.core.exceptions import AdCPSalesAgentError
from src.core.idempotency_canonical import canonical_plan_hash
from src.core.schemas._base import Snapshot
from src.core.schemas._base import Targeting as ResolvedTargeting
from src.core.schemas.delivery import DeliveryTotals
from src.core.schemas.notification import PushNotificationConfig
from src.core.schemas.pricing import AdCPPricingOption
from src.core.traffic_carrier import CreativeToTraffic, TrafficSize


class _AdapterValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ConnectionConfig(_AdapterValue):
    """Base for the registered adapter's typed connection document."""


class ProductConfig(_AdapterValue):
    """Base for the registered adapter's typed product document."""

    @classmethod
    def from_product_terms(cls, values: dict[str, Any], product: ProductAuthoringInputs) -> Self:
        """Materialize this adapter’s configuration when a seller binds a product."""
        return cls.model_validate(values)

    @property
    def requires_booking_review(self) -> bool:
        """Seller review policy carried by this product configuration."""
        return False


class AdServerConnection(_AdapterValue):
    """A caller-read connection snapshot, ready for the single adapter factory."""

    connection_id: str
    tenant_id: str
    adapter_key: str
    config: SerializeAsAny[ConnectionConfig]


class CatalogEntry(_AdapterValue):
    """One identifiable inventory object on the connection."""

    kind: str
    object_id: str
    name: str
    parent_id: str | None = None


class DeliveryRow(_AdapterValue):
    """Metrics for one vendor line item over the requested period."""

    metrics: DeliveryTotals
    by_placement: tuple[dict[str, Any], ...] = ()
    by_geo: tuple[dict[str, Any], ...] = ()
    by_device_type: tuple[dict[str, Any], ...] = ()


class DeliveryReport(_AdapterValue):
    """Keys are vendor line item identifiers in the requested placement."""

    rows: Mapping[str, DeliveryRow]
    currency: str
    totals: DeliveryTotals
    daily_breakdown: tuple[dict[str, Any], ...] = ()
    expected_availability: AwareDatetime | None = None


class SnapshotReport(_AdapterValue):
    """Keys are vendor line item identifiers on this connection."""

    # An explicit null is an unavailable reading. An omitted ID had no delivery rows.
    rows: Mapping[str, Snapshot | None]


class PackagePricing(_AdapterValue):
    """The selected pinned pricing option and the buyer's bid, without a second schema."""

    option: AdCPPricingOption
    bid_price: Decimal | None = None


class PackageToPlace[ProductConfigT: ProductConfig](_AdapterValue):
    """One fully resolved package; core computes its cost and volume once."""

    package_id: str
    product_id: str
    name: str
    delivery_type: LibraryDeliveryType
    product_config: SerializeAsAny[ProductConfigT]
    pricing: PackagePricing
    budget: Decimal
    unit_cost: Decimal
    volume: int
    pacing: LibraryPacing | None = None
    paused: bool = False
    formats_to_provide: tuple[LibraryPackageFormatSnapshot, ...] = ()
    # Transitional references still read by unmigrated adapters; snapshots remain authoritative.
    format_ids: tuple[LibraryFormatId, ...] = ()
    targeting_overlay: ResolvedTargeting | None = None
    creatives: tuple[CreativeToTraffic, ...] = ()


class BuyToPlace[ProductConfigT: ProductConfig](_AdapterValue):
    """The packages for one connection, in the buyer's original package order."""

    media_buy_id: str
    connection_id: str
    advertiser_id: str
    brand: LibraryBrandReference | dict[str, Any] | str | None = None
    po_number: str | None = None
    push_notification_config: PushNotificationConfig | None = None
    currency: str
    total_budget: Decimal
    start_time: AwareDatetime | Literal["asap"]
    end_time: AwareDatetime
    packages: tuple[PackageToPlace[ProductConfigT], ...]


class Plan(LibraryAdCPBaseModel, _AdapterValue):
    """An adapter's executable decisions, with one approval-hash implementation.

    Subclasses carry executable payloads and digests for nondumpable content, not
    transient source fields excluded by their model declarations. The current
    content is hashed on access: Pydantic's frozen setting is shallow, so caching
    could bind approval to stale content after a nested value changed.

    The SDK's public dump path builds deferred nested SDK serializers on demand;
    the internal value base retains frozen/extra-forbid configuration.
    """

    @property
    def content_hash(self) -> str:
        return canonical_plan_hash(self)


class HeldAssociation(_AdapterValue):
    """The vendor association this assignment's seller review deactivated."""

    package_id: str
    creative_id: str
    line_item_id: str
    platform_creative_id: str


class UpdatePlan(Plan):
    """Base for the adapter's resulting-state update plan."""


class CreativePlan(Plan):
    """Base for the adapter's creative and association execution plan."""

    held_associations: tuple[HeldAssociation, ...] = ()


class PlanRefusal(_AdapterValue):
    """A classified planning refusal; core alone translates it to a wire error."""

    problems: tuple[ErrorProblem, ...] = Field(min_length=1)


@dataclass(frozen=True)
class _BookedProductConfigs(Mapping[str, ProductConfig]):
    """Read-only package membership, including when a simulator copies a placement."""

    _by_package: dict[str, ProductConfig]

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_package)

    def __len__(self) -> int:
        return len(self._by_package)

    def __getitem__(self, package_id: str) -> ProductConfig:
        return self._by_package[package_id]


class Placement(_AdapterValue):
    """One connection's booked identifiers and actual creative slot facts."""

    connection_id: str
    media_buy_id: str
    advertiser_id: str
    order_id: str
    line_items: Mapping[str, tuple[str, ...]]
    product_configs: Mapping[str, SerializeAsAny[ProductConfig]] = Field(
        default_factory=dict, exclude=True, validate_default=True
    )
    creative_deadline: AwareDatetime | None = None
    held_associations: tuple[HeldAssociation, ...] = ()
    # Actual booked slots, not admitted creative options. None/missing key is unknown;
    # an empty tuple records a known empty slot set, which a planner may refuse.
    line_item_creative_sizes: Mapping[str, tuple[TrafficSize, ...]] | None = None

    @field_validator("product_configs")
    @classmethod
    def _freeze_configs(cls, value: Mapping[str, ProductConfig]) -> Mapping[str, ProductConfig]:
        return _BookedProductConfigs(dict(value))

    @model_validator(mode="after")
    def _sizes_belong_to_placement(self) -> Self:
        if any(hold.line_item_id not in self.line_items.get(hold.package_id, ()) for hold in self.held_associations):
            raise ValueError("Held associations must belong to their placed package")
        if self.line_item_creative_sizes is not None:
            owned_ids = {line_item_id for ids in self.line_items.values() for line_item_id in ids}
            if self.line_item_creative_sizes.keys() - owned_ids:
                raise ValueError("Booked creative sizes must belong to this placement's line items")
        return self


class Pause(_AdapterValue):
    kind: Literal["pause"] = "pause"
    package_id: str | None = None
    paused: bool


class Budget(_AdapterValue):
    kind: Literal["budget"] = "budget"
    package_id: str
    budget: Decimal
    volume: int


class Flight(_AdapterValue):
    kind: Literal["flight"] = "flight"
    package_id: str | None = None
    start_time: AwareDatetime | Literal["asap"]
    end_time: AwareDatetime


class Targeting(_AdapterValue):
    kind: Literal["targeting"] = "targeting"
    package_id: str
    targeting_overlay: ResolvedTargeting


class Pacing(_AdapterValue):
    kind: Literal["pacing"] = "pacing"
    package_id: str
    pacing: LibraryPacing


class Cancel(_AdapterValue):
    kind: Literal["cancel"] = "cancel"
    package_id: str | None = None


class Activate(_AdapterValue):
    kind: Literal["activate"] = "activate"


PackageChange = Annotated[Pause | Budget | Flight | Targeting | Pacing | Cancel | Activate, Field(discriminator="kind")]


class PlatformCreative(_AdapterValue):
    """An existing vendor creative and the size/content state used by its planner."""

    platform_creative_id: str
    size: TrafficSize | None = None
    outdated: bool = False


class AssignmentToTraffic(_AdapterValue):
    """One creative on one package, including routing and review-hold intent."""

    package_id: str
    creative: CreativeToTraffic
    weight: float | None = Field(default=None, ge=0, le=100)
    placement_refs: tuple[LibraryPlacementReference, ...] = ()
    platform_creatives: tuple[PlatformCreative, ...] = ()
    serving: bool = True


class CreativeTrafficSuccess(_AdapterValue):
    kind: Literal["success"] = "success"
    held_associations: tuple[HeldAssociation, ...] | None = None
    platform_creatives: tuple[PlatformCreative, ...]
    concept_id: str | None = None
    concept_name: str | None = None
    concept_source: str | None = None


class CreativeTrafficFailure(_AdapterValue):
    kind: Literal["failure"] = "failure"
    error: InstanceOf[AdCPSalesAgentError[Any]]


class TraffickedCreative(_AdapterValue):
    """A typed outcome for one assignment, preserving both its join keys."""

    package_id: str
    creative_id: str
    outcome: Annotated[CreativeTrafficSuccess | CreativeTrafficFailure, Field(discriminator="kind")]


class PartialPlacementFault(Exception):
    """Internal execution/compensation evidence, carried only as internal_detail."""

    def __init__(
        self,
        cause: BaseException | None,
        *,
        partial: Placement | None = None,
        compensated: tuple[Placement, ...] = (),
        uncompensated: tuple[Placement, ...] = (),
    ) -> None:
        super().__init__("Ad-server execution did not complete")
        self.__cause__ = cause
        self.partial = partial
        self.compensated = compensated
        self.uncompensated = uncompensated
