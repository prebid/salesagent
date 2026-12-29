"""Product-related Pydantic schemas for the AdCP protocol.

Extracted from src/core/schemas/__init__.py to reduce file size.
All classes are re-exported from src.core.schemas for backward compatibility.
"""

from typing import Annotated, Any, ClassVar

from adcp.types import BuyingMode, TargetingOverlay
from adcp.types import ProductCard as LibraryProductCard
from adcp.types import ProductCardDetailed as LibraryProductCardDetailed

# The legacy arm is imported from ``adcp.types.legacy``, the module that contains ONLY it.
# See the note in ``_base.py`` on why the module and not the ``adcp.types`` facade. All five
# names have a canonical twin, and reaching them through the facade makes which model this
# seller extends a property of the ``Legacy`` prefix: three of the twins (Product, Placement,
# ProductFilters) DROP ``format_ids`` outright, and the request/response pair keeps its own
# fields while repointing the nested item types (filters, products) at the canonical models.
from adcp.types.domains.core.media_buy_support_requirements import (
    ProductMediaBuySupportRequirements as LibraryProductMediaBuySupportRequirements,
)
from adcp.types.domains.media_buy.get_products_async_response_submitted import (
    GetProductsSubmitted as LibraryGetProductsSubmitted,
)
from adcp.types.domains.media_buy.get_products_rejected import GetProductsRejected as LibraryGetProductsRejected
from adcp.types.legacy import LegacyGetProductsRequest as LibraryGetProductsRequest
from adcp.types.legacy import LegacyGetProductsResponse as LibraryGetProductsResponse
from adcp.types.legacy import LegacyPlacement as LibraryPlacement
from adcp.types.legacy import LegacyProduct as LibraryProduct
from adcp.types.legacy import LegacyProductFilters as LibraryFilters
from pydantic import ConfigDict, Discriminator, Field, Tag, TypeAdapter, model_validator

from src.core.config import get_pydantic_extra_mode
from src.core.schemas._base import (
    _BRANCH_ADAPTERS,
    BuyerRequest,
    FormatId,
    FormatIdSlot,
    MediaBuyFrequencyCapSlot,
    NestedModelSerializerMixin,
    PinnedTargeting,
    SalesAgentAdcpResponse,
    SalesAgentBaseModel,
)
from src.core.schemas._dependencies import CompanionRules, SchemaDependencies, as_local, narrowed_from

# Private alias: product.py is star-imported by the package __init__, and a bare
# `PricingOption` import here would re-export the pricing wrapper over the legacy
# flat PricingOption that src.core.schemas still exposes (see pricing.py's naming note).
from src.core.schemas.pricing import AdCPPricingOption as _AdCPPricingOption


class ProductCard(LibraryProductCard):
    """Visual card for displaying products in user interfaces per AdCP spec.

    Extends library type - all fields inherited.
    Can be rendered via preview_creative or pre-generated.
    Standard card is 300x400px for marketplace display.
    """

    pass  # All fields inherited from library


class ProductCardDetailed(LibraryProductCardDetailed):
    """Detailed card with carousel and full specifications per AdCP spec.

    Extends library type - all fields inherited.
    Provides rich product presentation similar to media kit pages.
    """

    pass  # All fields inherited from library


class Placement(LibraryPlacement):
    """Extends library Placement with stricter field requirements.

    Library makes description and format_ids optional, but our implementation
    requires them for all placements.
    """

    model_config = ConfigDict(extra=get_pydantic_extra_mode())

    description: str = Field(..., description="Detailed description of the placement")
    format_ids: list[FormatId] = Field(
        ...,
        description="Supported creative formats for this placement",
        min_length=1,
    )


class Product(LibraryProduct):
    """Product schema extending library Product with internal fields.

    Inherits all AdCP-compliant fields from adcp library's Product,
    ensuring we stay in sync with spec updates. Adds only internal-only
    fields that we need for our implementation.

    This pattern ensures:
    - External serialization uses library Product (spec-compliant)
    - Internal code has extra fields it needs (implementation_config)
    - No conversion functions needed - inheritance handles it
    - Automatic updates when library Product changes
    """

    # reporting_capabilities is INHERITED as required (core/product.json /required). It used
    # to be redeclared here with a default, which relaxed a spec-required field -- the axis
    # the inheritance guard names -- so a wire model fabricated a value the row did not hold.
    # The default lives at the row-to-model edge instead (src/core/product_conversion.py
    # default_reporting_capabilities), for the rows that still store NULL; the NOT NULL
    # migration that retires it is salesagent-3cs7o.21.

    # Narrowed to the local pricing MEMBERS so every one carries our extra policy and the
    # derived is_fixed property. Same wire shape, same discriminator and same constraints
    # as the SDK field it overrides.
    #
    # The ELEMENTS, not a ``PricingOption`` RootModel wrapper. At the pinned SDK the SDK's own
    # field held such a wrapper and the local one subclassed it; the pinned SDK deletes the wrapper
    # (the fix for adcp-client-python#1077) and types the field as the arms, so holding a
    # wrapper here would be a RESHAPE of the parent rather than a narrowing of it -- the
    # thing the schema-inheritance guard exists to catch. A local wrapper outlived the SDK's
    # for one release on the stated grounds that call sites needed ``.root``; this field is
    # why that was false, and it is deleted.
    # The ``[assignment]`` ignore is invariance, not suppression: every local member
    # subclasses its SDK counterpart so every ELEMENT is assignable, but ``list`` is
    # invariant so the list types are not -- the same cost delivery.py's six breakdown
    # narrowings pay and for the same reason. The local union is also a strict narrowing
    # in ARMS: nine of the parent's ten, without RevenueSharePricingOption.
    pricing_options: list[Annotated[_AdCPPricingOption, Field(discriminator="pricing_model")]] = Field(  # type: ignore[assignment]
        description="Available pricing models for this product",
        min_length=1,
    )

    # Internal-only fields (not in AdCP spec)
    implementation_config: dict[str, Any] | None = Field(
        default=None,
        description="Internal: Ad server-specific configuration for implementing this product",
        exclude=True,  # Exclude from serialization by default
    )

    # Filter-related fields (not in AdCP Product spec, but needed for filtering)
    countries: list[str] | None = Field(
        default=None,
        description="Internal: Country codes (ISO 3166-1 alpha-2) where this product is available",
        exclude=True,  # Exclude from serialization by default
    )
    # channels: inherited from library Product as list[MediaChannel] | None (public per AdCP spec)

    # Principal access control
    allowed_principal_ids: list[str] | None = Field(
        default=None,
        description="Internal: Principal IDs that can see this product. NULL/empty means visible to all.",
        exclude=True,  # Exclude from serialization by default
    )

    @model_validator(mode="after")
    def validate_publisher_properties(self) -> "Product":
        """Validate publisher_properties per AdCP spec.

        Per AdCP spec, products must have at least one publisher property.
        """
        if not self.publisher_properties or len(self.publisher_properties) == 0:
            raise ValueError(
                "Product must have at least one publisher_property per AdCP spec. "
                "Properties identify the inventory covered by this product."
            )

        return self

    # Note: In AdCP V3, pricing is determined by field presence:
    # - fixed_price present = fixed pricing
    # - floor_price present = auction pricing with floor
    # The consolidated CpmPricingOption/VcpmPricingOption types handle this automatically.

    # No wire shaping of its own. implementation_config is Field(exclude=True) at its
    # declaration; expires_at is a PINNED field (core/product.json) and stays on the wire
    # -- a strip of it here used to hide a spec field. Nulls are omitted by exclude_none at
    # every typed level. Anonymous discovery retains nonempty options without price values.


class ProductFilters(LibraryFilters):
    """Product filters extending library Filters from AdCP spec.

    Inherits all AdCP-compliant filter fields from adcp library's Filters class,
    ensuring we stay in sync with spec updates. All fields come from the library:
    - delivery_type: Filter by delivery type (guaranteed, auction)
    - format_ids: Filter by specific format IDs
    - format_types: Filter by format types (video, display, audio)
    - is_fixed_price: Filter for fixed price vs auction products
    - min_exposures: Minimum exposures for measurement validity
    - standard_formats_only: Only return IAB standard formats

    This pattern ensures:
    - External requests use library Filters (spec-compliant)
    - We automatically get spec updates when library updates
    - No manual field duplication = no drift from spec

    It declares no local field. ``device_types`` used to be one, and the boundary made
    it unreachable: ``core/product-filters.json`` does not declare it, so the
    accepted-shape strip refuses it in development and drops it in production before the
    filter could ever run.
    """

    # Built as the local class, which carries core/format-id.json's ``dependencies``.
    format_ids: list[FormatIdSlot] | None = narrowed_from(LibraryFilters, "format_ids")

    @model_validator(mode="after")
    def _vendor_metric_entries_pin_something(self) -> "ProductFilters":
        """core/product-filters.json ``required_vendor_metrics.items.anyOf``.

        The library model leaves both pins optional, and an entry with neither would match
        any product that declares any vendor metric.
        """
        for position, entry in enumerate(self.required_vendor_metrics or ()):
            if entry.vendor is None and entry.metric_id is None:
                raise ValueError(f"required_vendor_metrics[{position}] must pin vendor, metric_id, or both")
        return self


class ProductMediaBuySupportRequirements(SchemaDependencies, LibraryProductMediaBuySupportRequirements):
    """``core/media-buy-support-requirements.json``, with its ``dependencies``:
    ``frequency_cap_constraints`` needs ``frequency_cap``."""

    _SCHEMA_DEPENDENCIES = {"frequency_cap_constraints": ("frequency_cap",)}


class GetProductsRequest(SchemaDependencies, BuyerRequest, LibraryGetProductsRequest):
    """Extends the pinned library ``GetProductsRequest``.

    ``buying_mode`` is the pinned enum made optional (#2710, D1).

    Library provides: account, brand, brief, buyer_campaign_ref, catalog,
    context, ext, fields, filters, pagination, property_list, refine.

    No internal-only field is declared here. ``product_selectors`` used to be, under
    ``exclude=True``; it was a non-spec ALIAS of the inherited spec field ``catalog``
    (identical annotation), it was read nowhere, no builder accepted it, and
    ``_get_products_impl`` is typed to the SDK's own request model, which never declared
    it -- so nothing could set it and nothing could read it. Deleted rather than moved to
    an extended model, because there is no caller for such a model to serve. See
    docs/development/building-tools.md.

    push_notification_config is inherited from the adcp library parent (added in the
    an earlier SDK); no local redeclaration.
    """

    TAGS: ClassVar[tuple[str, ...]] = (
        "products",
        "inventory",
        "catalog",
        "adcp",
    )

    # ``brand`` is INHERITED. It used to be declared WIDER (``| dict | str``) so the
    # announced shape would admit the brand shorthand -- that shorthand is no longer
    # accepted anywhere, the compat layer that coerced it was deleted whole, and the
    # redeclaration was narrowed back to the parent's own ``BrandReference | None`` with
    # the parent's own ``default=None``. What was left differed from the pin on one axis,
    # the description, so the only thing it still did was publish "Brand reference" in
    # place of the pin's text. This DTO announces the spec's shape and nothing else.

    model_config = ConfigDict(extra=get_pydantic_extra_mode())

    # Optional, where the pin requires it: get-products-request.json says sellers receiving a
    # pre-v3 request without buying_mode "SHOULD default to 'brief'", and a missing mode takes
    # the brief path (#2710, D1). A mode that IS sent must be one the pinned enum lists (#2117).
    # ``narrowed_from`` keeps the pin's own declaration, description included; only the default
    # (and so ``required``) differs.
    buying_mode: BuyingMode | None = narrowed_from(  # type: ignore[assignment]
        LibraryGetProductsRequest, "buying_mode", default=None
    )

    # media-buy/get-products-request.json's own ``dependencies``.
    _SCHEMA_DEPENDENCIES = {"catalog": ("brand",), "if_pricing_version": ("if_wholesale_feed_version",)}

    #: Each member the pin ties to one ``buying_mode``, one pin sentence per row. ``brief`` and
    #: ``refine`` are also required with their mode (get_products.mdx: refine "Required when
    #: `buying_mode` is `"refine"`"). The two feed tokens are ``allOf[1]``: when either is present,
    #: buying_mode is wholesale. A request without a mode is judged as brief, as the pin says it
    #: SHOULD be ("SHOULD default to 'brief'", #2710 D1), so it is refused a ``refine`` or a token
    #: but not required to carry a ``brief``.
    _COMPANION_RULES: ClassVar[CompanionRules | None] = CompanionRules(
        discriminator="buying_mode",
        only_when={
            "brief": BuyingMode.brief,  # /properties/brief
            "refine": BuyingMode.refine,  # /properties/refine
            "if_wholesale_feed_version": BuyingMode.wholesale,  # /properties/if_wholesale_feed_version, allOf[1]
            "if_pricing_version": BuyingMode.wholesale,  # allOf[1]
        },
        required=frozenset({"brief", "refine"}),
        default=BuyingMode.brief,
    )

    # Narrowed to the local classes, each of which carries its schema's ``dependencies`` or
    # holds one that does.
    filters: Annotated[LibraryFilters, as_local(ProductFilters)] | None = narrowed_from(
        LibraryGetProductsRequest, "filters"
    )
    targeting_overlay: Annotated[TargetingOverlay, as_local(PinnedTargeting)] | None = narrowed_from(
        LibraryGetProductsRequest, "targeting_overlay"
    )
    media_buy_frequency_cap: MediaBuyFrequencyCapSlot | None = narrowed_from(
        LibraryGetProductsRequest, "media_buy_frequency_cap"
    )
    required_media_buy_support: (
        Annotated[LibraryProductMediaBuySupportRequirements, as_local(ProductMediaBuySupportRequirements)] | None
    ) = narrowed_from(LibraryGetProductsRequest, "required_media_buy_support")


class GetProductsResult(SalesAgentAdcpResponse):
    """The shapes a get_products response can take, as one nameable type. See ``CreateMediaBuyResult``.

    A completed search is :class:`GetProductsResponse`. ``media-buy/get-products-rejected.json``
    and ``media-buy/get-products-async-response-submitted.json`` are the two others the pin
    defines; this seller returns them only to a sandbox account whose controller directive
    asks for them (:mod:`src.compliance_testing.sandbox_directives`).
    """


class GetProductsResponse(NestedModelSerializerMixin, LibraryGetProductsResponse, GetProductsResult):
    """Extends library GetProductsResponse - all fields inherited from AdCP spec.

    Per AdCP PR #113, this response contains ONLY domain data.
    Protocol fields (status, task_id, message, context_id) are added by the
    protocol layer (MCP, A2A, REST) via ProtocolEnvelope wrapper.
    """

    # Required (no default): pinned 3.1 get-products-response marks 'products'
    # required. The SDK base declares it optional (list | None); redeclare it
    # required so the model cannot construct an under-specified shape (#1399 Plan-B).
    products: list[LibraryProduct]


class GetProductsRejected(LibraryGetProductsRejected, GetProductsResult):
    """A brief the seller understood and declined: ``status: rejected``, a reason, optional suggestions."""


class GetProductsSubmitted(LibraryGetProductsSubmitted, GetProductsResult):
    """Discovery queued as a task: ``status: submitted`` and the ``task_id`` the buyer polls."""


def _get_products_branch(value: Any) -> str:
    """Which get_products shape a stored response is: the two task outcomes carry a const ``status``."""
    data = value if isinstance(value, dict) else value.__dict__
    status = data.get("status")
    return status if status in ("rejected", "submitted") else "completed"


_BRANCH_ADAPTERS[GetProductsResult] = TypeAdapter(
    Annotated[
        Annotated[GetProductsResponse, Tag("completed")]
        | Annotated[GetProductsRejected, Tag("rejected")]
        | Annotated[GetProductsSubmitted, Tag("submitted")],
        Discriminator(_get_products_branch),
    ]
)


class ProductCatalog(SalesAgentBaseModel):
    """E-commerce product feed information."""

    url: str = Field(..., description="URL to product catalog feed")
    format: str | None = Field(None, description="Feed format (e.g., 'google_merchant', 'json', 'xml')")
