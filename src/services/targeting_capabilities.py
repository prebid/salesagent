"""Targeting validation helpers: property_list support, geo overlap, overlay violations.

WHAT THIS MODULE NO LONGER CONTAINS, because none of it ran. Three top-level objects
are deleted and the reach of each was measured, not assumed:

* ``TARGETING_CAPABILITIES``, a 29-row table of ``TargetingCapability`` rows, read by
  exactly one function -- ``get_overlay_dimensions`` in this module;
* ``get_overlay_dimensions``, called from nowhere. The identically-named function at
  ``src/services/targeting_dimensions.py:344`` is a DIFFERENT function with a different
  signature, which is what made this one look reachable;
* ``FIELD_TO_DIMENSION``, a 29-entry map from ``Targeting`` field name to capability
  dimension, referenced nowhere in ``src/``, ``tests/`` or ``scripts/``.

The ``TargetingCapability`` schema class goes with them: the deleted table was its only
constructor anywhere.

Deleting the map matters beyond the dead lines, and that is why it is recorded here. Its
comment read "Both inclusion and exclusion variants map to the same capability dimension",
and the old module docstring said the seller's extension dimensions are ones "that adapters
actively support". Together those were the only statements in the repo about whether the
eighteen seller targeting dimensions are honoured -- and they are false for half of them:
no adapter and no tool reads ANY ``*_none_of`` field, or either ``connection_type_*``
field. A dead map asserting a capability that nothing checks is worse than no map, because
it answers the question the next reader would otherwise measure. salesagent-lh23b carries
the per-dimension table and the apply-exactly-or-reject decision it needs.
"""

from collections import Counter
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any, Final

from adcp.types.domains.enums.metro_system import MetroAreaSystem
from pydantic import BaseModel

from src.core.enum_helpers import enum_value
from src.core.errors.codes import ErrorCode
from src.core.errors.details import CapabilityRefusalDetails, EntityRefDetails, ErrorProblem, ValidationDetails
from src.core.exceptions import (
    AdCPAmbiguousBiddingPolicyError,
    AdCPCapabilityNotSupportedError,
    AdCPInvalidRequestError,
    AdCPValidationError,
)
from src.core.schemas import AdCPPackageUpdate, AnyTargeting, Error, Targeting
from src.core.validation_helpers import PACKAGES_FIELD, campaign_interval_violated, package_field_path

if TYPE_CHECKING:
    from src.core.database.models import Product, ProductVersion

#: Whether a buyer can sync catalogs to this seller. False until a sync_catalogs tool
#: ships. ONE fact with two readers: get_adcp_capabilities declares it as
#: ``catalog_management``, and :func:`raise_if_undeclared_overlay_dimension` refuses
#: ``store_catchments`` -- a dimension that references a synced catalog -- while it is False.
CATALOG_MANAGEMENT_SUPPORTED: Final[bool] = False


def supports_property_list_filtering(adapter: object | type | None) -> bool:
    """Return True iff the bound adapter compiles ``targeting_overlay.property_list``.

    Today no adapter sets ``supports_property_list_filtering=True``; the
    declaration in ``get_adcp_capabilities`` is the canonical "False until an
    adapter actually compiles it" anchor. When Kevel's siteId resolver lands,
    Kevel's adapter class will set this ClassVar to True and the helper will
    start returning True for tenants on Kevel. Other adapters hard-reject, at
    which point this advisory path is unreachable for them. Centralizing the
    check here keeps the wire declaration (capabilities) and the per-call
    advisory (this module) in lockstep with one source of truth.

    Accepts either an adapter INSTANCE (the post-construction create_media_buy
    path) or an adapter CLASS (the principal-free capabilities-read path,
    salesagent-dn2s) — the flag is a class attribute either way.
    """
    if adapter is None:
        return False
    adapter_class = adapter if isinstance(adapter, type) else adapter.__class__
    return bool(getattr(adapter_class, "supports_property_list_filtering", False))


def _unsupported_package_member(
    member_path: str, capability: str, package_index: int
) -> AdCPCapabilityNotSupportedError:
    """The one UNSUPPORTED_FEATURE refusal for a package member this seller cannot apply.

    ``field`` is the indexed pointer to the member (``packages[0].targeting_overlay.x``) and
    ``details`` names the capability the seller lacks and the package that asked, so every
    refusal of this request phase -- an unapplied package field on update, an undeclared
    overlay dimension on create or update -- has the same shape.
    """
    return AdCPCapabilityNotSupportedError(
        details=CapabilityRefusalDetails(capability=capability, package_index=package_index),
        field=package_field_path(member_path, package_index),
    )


def refuse_unsupported_package_members(packages: Sequence[Any] | None, names: Sequence[str]) -> None:
    """Refuse the first package that sets one of ``names``, a package field this seller cannot apply.

    Callers raise it before a unit of work opens, so nothing is persisted. Names are read
    without a default, so a pin that renames one fails loudly instead of never matching.
    """
    for index, package in enumerate(packages or ()):
        for name in names:
            if getattr(package, name) is not None:
                raise _unsupported_package_member(name, name, index)


def refuse_ambiguous_bidding(packages: Sequence[Any] | None) -> None:
    """Refuse a package carrying a non-null ``bidding`` object beside ``bid_price``.

    ``enums/error-code.json`` AMBIGUOUS_BIDDING_POLICY: "Sellers MUST reject rather than
    choosing a winner." Both tools raise it ahead of their unapplied-field refusal, which
    would otherwise answer UNSUPPORTED_FEATURE for either member alone and hide the more
    specific refusal. ``bidding: null`` beside ``bid_price`` is allowed by the pin and reads
    as ``None`` here, so it passes. The members are read by attribute with no default, so a
    pin that renames one fails loudly here instead of never matching.
    """
    for index, package in enumerate(packages or ()):
        if all(getattr(package, name) is not None for name in AdCPPackageUpdate.AMBIGUOUS_BIDDING_MEMBERS):
            raise AdCPAmbiguousBiddingPolicyError(
                details=EntityRefDetails(package_id=getattr(package, "package_id", None), package_index=index),
                field=f"packages[{index}]",
            )


def unapplied_fields(model: type[BaseModel], *handled: Collection[str]) -> tuple[str, ...]:
    """The fields *model* declares minus every field in *handled*, DERIVED by subtraction.

    So a field the pin adds is refused the moment the SDK declares it, whether or not anybody
    remembered to list it (``media_buy_update._UNAPPLIED_PACKAGE_FIELDS`` has the reasoning).
    """
    return tuple(name for name in model.model_fields if not any(name in names for names in handled))


def refuse_unapplied_request_fields(request: Any, names: Sequence[str]) -> None:
    """Refuse a request setting one of ``names``, a top-level field this seller cannot apply.

    The aggregate counterpart of :func:`refuse_unsupported_package_members`, for the same
    phase: callers raise it before anything is written. A field at its declared default asks
    for nothing (``paused`` defaults to false). ``budget_allocation`` is applied only
    in its fixed mode, which is what omitting it means ("Omission means fixed allocation");
    ``seller_optimized`` needs ``media_buy.features.seller_optimized_budget``, which this
    seller does not advertise.
    """
    declared = type(request).model_fields
    refused = [name for name in names if getattr(request, name) != declared[name].default]
    if request.budget_allocation is not None and enum_value(request.budget_allocation.mode) != "fixed":
        refused.append("budget_allocation")
    if refused:
        raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability=refused[0]), field=refused[0])


# ─── property_list targeting helpers ────────────────────────────────────
#
# Spec scope: these helpers only handle ``property_list``. The AdCP.0
# spec governs ``property_list`` via a per-product flag
# (``Product.property_targeting_allowed``) and a per-capability declaration
# (``MediaBuyFeatures.property_list_filtering``). ``collection_list`` and
# ``collection_list_exclude`` use a different mechanism — capability-level
# only — declared in ``get_adcp_capabilities`` per
# ``core/targeting.json:collection_list``: "Seller must declare support in
# get_adcp_capabilities." There is no per-product flag for collection_list,
# so the asymmetry below is spec-defined, not an oversight. This seller declares
# neither, so :func:`raise_if_undeclared_overlay_dimension` refuses both.


def build_property_list_unsupported_advisories(
    packages: list[Any] | None,
    capability_supported: bool,
) -> list[Error]:
    """Build per-package ``UNSUPPORTED_FEATURE`` advisories for property_list use.

    ``error-handling.mdx`` describes non-fatal errors as
    "populate only the payload... MUST NOT populate ``adcp_error``" — i.e.
    advisories ride on the success envelope. Buyers see the silent-drop
    window during the rollout of property_list round-trip and adapter
    compilation, without the request being rejected.

    Returns Error objects for each package whose ``targeting_overlay.property_list``
    is set when the bound adapter does not compile the field. Caller appends
    to ``CreateMediaBuySuccess.errors`` / ``UpdateMediaBuySuccess.errors``.
    """
    if capability_supported or not packages:
        return []

    return _property_list_advisories([(package, False) for package in packages])


def _property_list_advisories(package_support: list[tuple[Any, bool]]) -> list[Error]:
    advisories: list[Error] = []
    for index, (package, supported) in enumerate(package_support):
        overlay = getattr(package, "targeting_overlay", None)
        if supported or overlay is None or getattr(overlay, "property_list", None) is None:
            continue
        advisories.append(
            # message, suggestion and recovery all come from CODE_TABLE via the
            # code. What is specific to THIS advisory -- which package, and which
            # capability is off -- travels structurally: field names the rejected
            # path, details names the feature.
            Error.of(
                ErrorCode.UNSUPPORTED_FEATURE,
                field=f"packages[{index}].targeting_overlay.property_list",
                details=CapabilityRefusalDetails(capability="property_list_filtering"),
            )
        )
    return advisories


def property_list_unsupported_advisories(
    packages: list[Any] | None,
    adapter: object | None,
) -> list[Error] | None:
    """High-level wrapper: build advisories or return ``None`` when none apply.

    Single entry point for both create and update paths; mirrors
    ``MediaBuyFeatures.property_list_filtering`` source-of-truth via
    ``supports_property_list_filtering()`` so the per-call advisory and the
    capability declaration cannot drift. ``None`` (not ``[]``) so the
    optional ``errors`` field round-trips cleanly through
    ``model_dump(exclude_none=True)``.
    """
    advisories = build_property_list_unsupported_advisories(packages, supports_property_list_filtering(adapter))
    return advisories or None


def booked_property_list_advisories(packages, adapters_by_product) -> list[Error] | None:
    """Keep request positions when each package has its own selected adapter."""
    return (
        _property_list_advisories(
            [
                (package, supports_property_list_filtering(adapters_by_product[package.product_id]))
                for package in packages
            ]
        )
        or None
    )


def validate_property_targeting_allowed(
    product: "Product | ProductVersion | None", targeting_overlay: AnyTargeting | None
) -> str | None:
    """Reject property_list targeting against products that disallow it.

    (core/product.json ``property_targeting_allowed``): "Sellers
    SHOULD return a validation error if the product has
    property_targeting_allowed: false."

    Used at both create_media_buy and update_media_buy validation sites; pulled
    here so the rule lives in one place. Pair with
    ``raise_if_property_targeting_violations`` to convert collected violations
    into the wire-shape AdCPValidationError.

    Returns a violation message string, or None when targeting is allowed or
    when the product is missing (caller is responsible for surfacing the
    not-found error via a separate path; this helper must not crash on None).
    """
    if product is None:
        return None
    if (
        targeting_overlay is not None
        and targeting_overlay.property_list is not None
        and not product.property_targeting_allowed
    ):
        return f"Product {product.product_id} does not allow property_list targeting (property_targeting_allowed=false)"
    return None


def raise_if_property_targeting_violations(violations: list[str]) -> None:
    """Raise ``AdCPValidationError`` when any property_targeting violations were collected.

    Centralizes the wire-error envelope shape for property_list rejection so
    create and update paths emit byte-identical error responses (same code,
    same field, same details shape). Caller collects ``violations`` using
    ``validate_property_targeting_allowed()`` — product resolution differs
    between create's in-memory ``product_map`` and update's
    ``uow.products.get_by_id`` lookup, so the collection stays at the call
    site; only the raise shape is shared.
    """
    if violations:
        # The COLLECTION: violations are gathered across every package before this
        # raises, so no single element is at fault and the array parameter is what
        # the pointer names. Which packages violated travels in details
        # (salesagent-rfxfu).
        raise AdCPValidationError(
            field=PACKAGES_FIELD,
            # list[str] of prose -> reasons. The dict-shaped `violations` the two
            # overlay sites pass is a different shape under the same old name.
            details=ValidationDetails(reasons=violations),
        )


def raise_if_campaign_frequency_cap_invalid(overlays: Sequence[AnyTargeting | None]) -> None:
    """Refuse a package frequency cap whose ``suppress`` or ``window`` is a campaign Duration
    with ``interval != 1`` (core/duration.json, see ``campaign_interval_violated``).

    *overlays* are the packages' ``targeting_overlay`` values in request order, so the pointer
    names the package and the Duration at fault. :func:`refuse_invalid_package_overlays` calls
    it for both create_media_buy and update_media_buy, before anything is written.
    """
    for index, overlay in enumerate(overlays):
        cap = overlay.frequency_cap if overlay is not None else None
        if cap is None:
            continue
        for slot in ("suppress", "window"):
            if campaign_interval_violated(getattr(cap, slot)):
                raise AdCPValidationError(
                    field=package_field_path(f"targeting_overlay.frequency_cap.{slot}.interval", index)
                )


# Geo inclusion/exclusion field pairs for same-value overlap detection.
# Per adcp PR #1010: sellers SHOULD reject when the same value appears in both
# the inclusion and exclusion field at the same level.
_GEO_SIMPLE_PAIRS: list[tuple[str, str]] = [
    ("geo_countries", "geo_countries_exclude"),
    ("geo_regions", "geo_regions_exclude"),
]
_GEO_STRUCTURED_PAIRS: list[tuple[str, str]] = [
    ("geo_metros", "geo_metros_exclude"),
    ("geo_postal_areas", "geo_postal_areas_exclude"),
]


def extract_simple_values(items: list) -> set[str]:
    """Extract string values from a list of GeoCountry/GeoRegion (RootModel[str]) or plain strings."""
    return {getattr(item, "root", item) for item in items}


def extract_system_values(items: list) -> dict[str, set[str]]:
    """Extract ``{system: set(values)}`` from geo items that carry a system and values.

    Reads ``system``/``values`` off whatever it is given rather than gating on a list of
    known classes. The gate that used to be here named ``GeoMetro`` and ``PostalArea``
    and dropped everything else through a bare ``else: continue`` — so an item type it
    did not recognise produced no values, and the caller could not tell that from a
    genuine absence of overlap.

    The drop was real but MASKED, and the distinction matters. The SDK emits a distinct
    class per position, and the pin's ``geo_metros_exclude`` elements are
    ``GeoMetrosExcludeItem``, which does NOT subclass ``GeoMetro`` — unlike the countries
    and regions exclude types, which do subclass their include-side classes. That element
    type would have fallen straight through the gate. It never did, because the schema
    redeclared the field as ``list[GeoMetro]``, so Pydantic coerced every value to the
    include-side class before this function saw it.

    So the redeclaration was load-bearing: it existed to keep one field out of a swallow
    that still ate every other unrecognised type. Deleting the gate is what makes it
    unnecessary, which is why the redeclaration could be removed in the same change rather
    than kept with a comment explaining why it must stay.
    """
    by_system: dict[str, set[str]] = {}
    for item in items:
        if isinstance(item, dict):
            system = enum_value(item.get("system", ""))
            vals = set(item.get("values", []))
        else:
            system = enum_value(item.system)
            vals = set(item.values)
        if system is None:
            continue
        by_system.setdefault(system, set()).update(vals)
    return by_system


#: The country every Nielsen DMA lies in.
NIELSEN_DMA_COUNTRY = "US"


def region_country(code: str) -> str:
    """The ISO 3166-1 country of an ISO 3166-2 region code: the part before ``-``.

    The pinned ``geo_regions`` item pattern (``^[A-Z]{2}-[A-Z0-9]{1,3}$``, core/targeting.json)
    guarantees the ``-``.
    """
    return code.split("-", 1)[0]


def nielsen_dma_codes(metros: list | None) -> set[str]:
    """The Nielsen DMA codes in a ``geo_metros`` field; other systems' entries are not read."""
    return extract_system_values(metros or []).get(MetroAreaSystem.nielsen_dma.value, set())


def _geo_inclusions(targeting: AnyTargeting) -> dict[str, tuple[set[str], set[str]]]:
    """Per finer inclusion field, ``(named, kept)``: the codes the buyer named, and those inside a listed country.

    Inclusion fields combine with AND (docs/reference/migration/geo-targeting.mdx), so a
    region or Nielsen DMA outside every listed country names no place the buy may deliver.
    ``kept`` is ``named`` when ``geo_countries`` is absent. The one place the containment
    the codes state is computed.

    Ceiling: postal areas and non-Nielsen metro systems are not cut. No adapter books them
    against countries today (GAM refuses both); an adapter that adds them extends this
    function rather than computing its own containment.
    """
    regions = extract_simple_values(targeting.geo_regions or [])
    dmas = nielsen_dma_codes(targeting.geo_metros)
    if not targeting.geo_countries:
        return {"geo_regions": (regions, regions), "geo_metros": (dmas, dmas)}
    countries = extract_simple_values(targeting.geo_countries)
    return {
        "geo_regions": (regions, {code for code in regions if region_country(code) in countries}),
        "geo_metros": (dmas, dmas if NIELSEN_DMA_COUNTRY in countries else set()),
    }


def geo_disjoint_inclusions(targeting: AnyTargeting) -> list[ErrorProblem]:
    """One problem per code of an inclusion field whose codes all lie outside the listed countries.

    Such an overlay names no place at all: its inclusion fields AND to nothing, so the buy
    could never deliver. The spec is silent on this case; it is refused like the same-value
    overlap (docs/media-buy/advanced-topics/targeting.mdx, Exclusion Semantics), as data:
    the field and the code, under the pin's canonical ``rejected_value``.
    """
    return [
        ErrorProblem(field=field, rejected_value=code)
        for field, (named, kept) in _geo_inclusions(targeting).items()
        if named and not kept
        for code in sorted(named)
    ]


def geo_inclusion_cut(targeting: AnyTargeting) -> tuple[set[str], set[str]]:
    """The regions and Nielsen DMAs the overlay's inclusion fields AND to: ``(regions, dmas)`` cut to the listed countries."""
    inclusions = _geo_inclusions(targeting)
    return inclusions["geo_regions"][1], inclusions["geo_metros"][1]


def collect_targeting_violations(targeting: AnyTargeting) -> dict[str, object]:
    """Assemble every targeting-overlay violation into buyer-facing ``details``.

    THE one place the per-dimension validators are composed. Both tools that validate an
    overlay -- create_media_buy and update_media_buy -- called them by hand and
    concatenated the results, which meant the same logical operation lived in two places
    and a new validator would have to be wired into both (DRY, CLAUDE.md). Neither call
    site read what it collected: both raised and discarded it.

    Returns a mapping suitable for ``AdCPInvalidRequestError(details=...)``, carrying only
    the keys that actually have content so the buyer can tell the reasons apart:

        geo_overlaps              {include, exclude, values} per conflicting field pair,
                                  plus `system` for metro/postal pairs
        keyword_duplicates        {keyword, match_type} per pair keyword_targets repeats
        problems                  {field, rejected_value} per code of an inclusion
                                  field whose codes all lie outside the listed
                                  countries (geo_disjoint_inclusions)

    Empty mapping means the overlay is clean, so the caller can branch on truthiness.

    These are BUSINESS RULES, discovered by checking them. Schema SHAPE is not among
    them and deliberately so: an unknown targeting field is rejected by pydantic at model
    construction (``Targeting`` resolves ``extra`` through ``get_pydantic_extra_mode()`` --
    ``forbid`` in dev/CI, ``ignore`` in production), so it never reaches business logic.
    A ``model_extra`` scan lived here until salesagent-3dawm.9 and could not fire in
    either mode. A "managed-only dimension" check lived here too, over a single seller
    key/value field the pinned core/targeting.json does not declare; the field and the
    check are gone (salesagent-3cs7o.22), and such a request is refused as an undeclared
    field, at model construction, like any other.

    Values, never sentences: the buyer-facing sentence is a function of the error CODE
    through CODE_TABLE, and a sentence in ``details`` is that message smuggled back in
    (salesagent-3dawm.9). The code is INVALID_REQUEST with ``field='targeting_overlay'``
    for every kind -- graded that way by UC-002 @ext-f and UC-003 @*-targeting-overlay --
    so ``details`` is what distinguishes them, not the code.
    """
    candidates: dict[str, object] = {
        "geo_overlaps": geo_overlap_conflicts(targeting),
        "keyword_duplicates": keyword_duplicate_pairs(targeting),
        "problems": geo_disjoint_inclusions(targeting),
    }
    return {key: value for key, value in candidates.items() if value}


def keyword_duplicate_pairs(targeting: AnyTargeting) -> list[dict[str, str]]:
    """The (keyword, match_type) pairs ``keyword_targets`` carries more than once.

    core/targeting.json keyword_targets: "Each keyword is identified by the tuple (keyword,
    match_type) ... Sellers SHOULD reject duplicate (keyword, match_type) pairs within a single
    request." A shape rule, so it is checked before :func:`raise_if_undeclared_overlay_dimension`
    asks whether this seller applies keywords at all.
    """
    pairs = Counter((target.keyword, enum_value(target.match_type)) for target in targeting.keyword_targets or ())
    return [{"keyword": keyword, "match_type": match_type} for (keyword, match_type), n in pairs.items() if n > 1]


#: The overlay dimensions this seller applies, explicitly: each has a reader under
#: ``src/adapters`` that turns it into ad-server targeting, or that refuses it for that adapter.
#: GAM applies the geo pairs, ``device_type_any_of`` / ``device_platform`` through
#: ``Targeting.device_form_factors``, ``media_type_any_of``, ``custom`` and the AXE segments;
#: Kevel adds keywords and audiences, and Triton content categories; GAM and the mock refuse
#: ``os_any_of``, ``browser_any_of``, ``content_cat_any_of``, ``keywords_any_of``, the postal
#: pair and audiences with their own UNSUPPORTED_FEATURE, which stays theirs. ``property_list``
#: and ``store_catchments`` have their own gates below.
#:
#: NOT the capabilities builder (``src/services/seller_capabilities.py``), which declares four
#: geo fields and would refuse every other dimension here that an adapter applies.
_APPLIED_OVERLAY_DIMENSIONS: frozenset[str] = frozenset(
    {
        "audiences_any_of",
        "axe_exclude_segment",
        "axe_include_segment",
        "browser",
        "browser_any_of",
        "content_cat_any_of",
        "custom",
        "device_platform",
        "device_type",
        "device_type_any_of",
        "frequency_cap",
        "geo_countries",
        "geo_countries_exclude",
        "geo_metros",
        "geo_metros_exclude",
        "geo_postal_areas",
        "geo_postal_areas_exclude",
        "geo_regions",
        "geo_regions_exclude",
        "keywords_any_of",
        "media_type_any_of",
        "os_any_of",
        "property_list",
        "signals",
        "store_catchments",
    }
)

#: Every other overlay dimension: declared by the pin, read by nothing, DERIVED by subtraction so
#: a dimension the pin adds is refused as soon as the SDK declares it. Accepting one answers
#: success for targeting nothing applies, which core/targeting.json forbids: "A fresh
#: create/update request MUST be applied exactly or rejected"; for ``geo_places``, "reject
#: unsupported entries rather than silently dropping them".
UNAPPLIED_OVERLAY_DIMENSIONS: tuple[str, ...] = unapplied_fields(Targeting, _APPLIED_OVERLAY_DIMENSIONS)


def raise_if_undeclared_overlay_dimension(targeting: AnyTargeting, package_index: int) -> None:
    """Refuse an overlay carrying a dimension this seller cannot apply (UNSUPPORTED_FEATURE).

    The one refusal for both tools that accept an overlay, so create and update cannot answer
    the same targeting differently. ``field`` names the dimension on the package that sent it;
    ``details.capability`` names the declaration the seller lacks.

    Two sources of "cannot apply": the :data:`UNAPPLIED_OVERLAY_DIMENSIONS`, each its own
    capability, and ``store_catchments`` while :data:`CATALOG_MANAGEMENT_SUPPORTED` is False.
    A store_catchments entry targets stores "from a synced store catalog", its ``catalog_id``
    being a "Synced store-type catalog ID from sync_catalogs" (core/targeting.json); with no
    catalog management no such catalog exists. ``targeting.mdx``: "unsupported dimensions ...
    produce ``UNSUPPORTED_FEATURE``" with an exact ``error.field``.
    """
    refused = [
        (dimension, dimension)
        for dimension in UNAPPLIED_OVERLAY_DIMENSIONS
        if getattr(targeting, dimension) is not None
    ]
    if targeting.store_catchments and not CATALOG_MANAGEMENT_SUPPORTED:
        refused.append(("store_catchments", "catalog_management"))
    if refused:
        dimension, capability = refused[0]
        raise _unsupported_package_member(f"targeting_overlay.{dimension}", capability, package_index)


def refuse_invalid_package_overlays(overlays: Sequence[AnyTargeting | None]) -> None:
    """Refuse the packages' overlays, in package order: request faults first, then capability gaps.

    THE one overlay check for create_media_buy and update_media_buy, so the two tools answer
    the same overlay with the same code. ``overlays[i]`` is package ``i``'s overlay (``None``
    when it sent none). Every overlay is checked for a request fault before any is asked
    whether this seller applies what it names, so a request fault outranks a capability gap.
    The first package with a fault is the one refused, with that package's violations. The
    request faults are the shape rules (INVALID_REQUEST), then a campaign frequency-cap
    Duration whose interval is not 1 (VALIDATION_ERROR).
    """
    sent = [(index, overlay) for index, overlay in enumerate(overlays) if overlay is not None]
    for _, overlay in sent:
        violations = collect_targeting_violations(overlay)
        if violations:
            raise AdCPInvalidRequestError(details=ValidationDetails(**violations), field="targeting_overlay")
    raise_if_campaign_frequency_cap_invalid(overlays)
    for index, overlay in sent:
        raise_if_undeclared_overlay_dimension(overlay, index)


def geo_overlap_conflicts(targeting: AnyTargeting) -> list[dict[str, object]]:
    """Reject same-value overlap between geo inclusion and exclusion fields.

    Per AdCP spec (adcp PR #1010): sellers SHOULD reject requests where the
    same value appears in both the inclusion and exclusion field at the same
    level (e.g., geo_countries: ["US"] with geo_countries_exclude: ["US"]).

    Returns one RECORD per conflicting field pair -- ``{include, exclude, values}``, plus
    ``system`` for the structured pairs -- rather than a sentence, so the colliding values
    reach the buyer as data (salesagent-3dawm.9).
    """
    violations: list[dict[str, object]] = []

    # Simple fields: countries, regions (RootModel[str] or plain strings)
    for include_field, exclude_field in _GEO_SIMPLE_PAIRS:
        include_vals = getattr(targeting, include_field, None)
        exclude_vals = getattr(targeting, exclude_field, None)
        if not include_vals or not exclude_vals:
            continue
        inc_set = extract_simple_values(include_vals)
        exc_set = extract_simple_values(exclude_vals)
        overlap = sorted(inc_set & exc_set)
        if overlap:
            violations.append({"include": include_field, "exclude": exclude_field, "values": overlap})

    # Structured fields: metros, postal_areas (system + values)
    for include_field, exclude_field in _GEO_STRUCTURED_PAIRS:
        include_vals = getattr(targeting, include_field, None)
        exclude_vals = getattr(targeting, exclude_field, None)
        if not include_vals or not exclude_vals:
            continue
        inc_by_system = extract_system_values(include_vals)
        exc_by_system = extract_system_values(exclude_vals)
        for system in sorted(set(inc_by_system) & set(exc_by_system)):
            overlap = sorted(inc_by_system[system] & exc_by_system[system])
            if overlap:
                violations.append(
                    {"include": include_field, "exclude": exclude_field, "system": system, "values": overlap}
                )

    return violations
