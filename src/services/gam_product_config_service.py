"""The GAM creative slots a product's format declarations state.

GAM's product configuration (the defaults a product is seeded with, and the check a booking
runs) is the GAM adapter's own, in ``src/adapters/gam/product_config.py``.
"""

import logging
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from src.core.format_resolver import upgraded_reference
from src.core.format_satisfaction import declared_size_mode, product_declarations

logger = logging.getLogger(__name__)

#: Each canonical ``format_kind`` GAM has a creative family for, in the vocabulary
#: ``implementation_config["supported_format_types"]`` is written in. ONE table rather than a
#: native set beside a type set, because the native decision IS a family: a native line item
#: takes a 1x1 slot and lets its creative template decide the rendered size, which
#: ``managers/orders.py`` renders as ``creativeSizeType: "NATIVE"``, and that is where the
#: native row is grounded. ``formats/canonical/native_in_feed.json``'s ``main_image_sizes``
#: is the native image ASSET's size, not the slot's, so it is deliberately not read.
#:
#: HAND-WRITTEN ON PURPOSE, and it cannot be otherwise: a canonical kind's GAM creative type
#: is a judgement about a vendor, stated nowhere in the pin. What IS derived is that every
#: key names a kind the pin declares and that the pin has grown no kind this table ignores
#: silently -- ``tests/unit/test_gam_placeholders_from_snapshots.py`` asserts both against
#: ``core/product-format-declaration.json``'s discriminator, so a pin bump that adds a kind
#: fails there rather than being classified by accident.
#:
#: FOUR OF THE PIN'S SIXTEEN KINDS ARE DELIBERATELY ABSENT -- ``agent_placement``,
#: ``coordinated_placements``, ``sponsored_placement`` and ``custom``. Each is a composition
#: contract or a seller-defined shape rather than a creative of a GAM type, and none of them
#: states a slot size. They contribute no placeholder and are NOT refused: GAM makes no claim
#: that it cannot place them, so a refusal would have nothing to cite, and ``custom`` is by
#: definition whatever this seller defines it to be. The audio rows ARE here, because GAM
#: states the opposite -- it has no standalone audio line item, which is the refusal
#: ``managers/orders.py`` already raises for the deprecated arm.
_GAM_FAMILY_BY_KIND = {
    "display_tag": "display",
    "html5": "display",
    "image": "display",
    "image_carousel": "display",
    "responsive_creative": "display",
    "seller_rendered_stateful_display": "display",
    "native_in_feed": "native",
    "video_hosted": "video",
    "video_vast": "video",
    "audio_daast": "audio",
    "audio_hosted": "audio",
    "audio_vast": "audio",
}


def gam_format_family(kind: str) -> str | None:
    """The GAM creative family *kind* traffics as, or ``None`` when this seller has none.

    The one reader of :data:`_GAM_FAMILY_BY_KIND`, so that the adapter's
    ``supported_format_types`` gate and this module's slot derivation classify a kind the
    same way. ``None`` is a real answer and not an error: see the table's own note on the
    four kinds it does not classify.
    """
    return _GAM_FAMILY_BY_KIND.get(kind)


def gam_placeholder(width: int, height: int, *, is_native: bool = False) -> dict[str, Any]:
    """One GAM creative placeholder: a slot size, and how many creatives GAM waits for.

    ``int()`` because the pinned params generate scalar wrappers over ``int``
    (``adcp.types._scalar.ScalarInt``); the value compares and serializes as an ``int``
    either way, and naming the type here keeps the seeded document plain.
    """
    return {"width": int(width), "height": int(height), "expected_creative_count": 1, "is_native": is_native}


def declared_gam_slots(declarations: Iterable[Any]) -> list[dict[str, Any]]:
    """The distinct GAM slots *declarations* state, each read by ATTRIBUTE.

    The CANONICAL arm, read as a first-class input. ``format_kind`` is the identity every
    layer of this seller shares, and ``core/product-format-declaration.json`` (AdCP)
    makes ``params`` the per-kind canonical schema -- so a slot size is stated there, in the
    arm the pin calls "the authoring path", and not only on the deprecated one.

    TWO CALLERS, TWO DIFFERENT PINNED CLASSES, and that is why this takes ``Iterable[Any]``
    and reads ``.format_kind`` / ``.params`` rather than validating. The product seeder
    hands it ``ProductFormatDeclaration`` arms (via :func:`product_declarations`, which
    normalizes an ORM row's documents); the GAM order manager hands it
    ``PackageFormatSnapshot`` arms off a package's recorded ``formats_to_provide``
    (``salesagent-ol033.8``). Those are SIBLING generated unions over the same discriminator
    -- a snapshot is ``allOf`` over the declaration schema plus package bindings -- so
    re-validating one into the other is the class confusion that answered INTERNAL_ERROR for
    every product of a tenant once (``salesagent-1d5z4``) and silently killed an approval
    with no adapter call at all. Attribute reading is the adoption CLAUDE.md names for
    exactly this, and both classes answer both attributes.

    THE DIMENSIONS are :func:`format_satisfaction.declared_size_mode`'s, the reading the
    creative reader takes too: a fixed ``width``/``height`` or ``sizes[]`` (a declaration
    accepting several fixed sizes is several GAM slots). A declaration stating only a RANGE
    -- ``min_width``/``max_width`` on ``image``, ``video_hosted`` and ``video_vast`` --
    yields NO slot. A range is not a
    slot size, and picking an endpoint would be the same invention as the 640x480 constant
    this replaced; each caller decides what no slot means for it (the seeder defaults, the
    adapter falls through to the deprecated arm).

    DEDUPLICATED, because two declarations reaching one size are one slot: see
    :func:`_one_per_slot`.
    """
    slots: list[dict[str, Any]] = []
    for declaration in declarations:
        kind = str(declaration.format_kind)
        if gam_format_family(kind) == "native":
            slots.append(gam_placeholder(1, 1, is_native=True))
            continue

        sizes, _ranges = declared_size_mode(declaration)
        if sizes:
            slots.extend(gam_placeholder(size.width, size.height) for size in sizes)
            continue

        logger.warning(
            "Format declaration of kind %r states no fixed slot size, so it contributes no GAM creative placeholder.",
            kind,
        )
    return _one_per_slot(slots)


def _legacy_placeholders(formats: Any) -> list[dict[str, Any]]:
    """The GAM slots a product's deprecated ``format_ids[]`` imply.

    ONE call answers both halves of the question. ``upgrade_legacy_format_id`` (through
    ``format_resolver.upgraded_reference``, which canonically addresses the entry) keeps the
    width and height a stored entry CARRIES (the format picker emits
    ``{agent_url, id: "display_image", width, height}`` for a parameterized selection, and
    ``_parse_format_entries`` stores it) and derives them from the id when the entry states
    none (``display_728x90_image`` -> 728x90). It accepts the entry as a document, a model
    or a bare string, so the two storage patterns need no branch here.

    THE EIGHT-MEMBER DIMENSION MAP THAT STOOD HERE IS GONE, and not only because nothing
    reached it: measured against ``tests/fixtures/creative_formats/reference_formats.json``,
    its keys (``display_300x250``, ``display_320x100``, ``display_300x50``) match no id in
    the catalogue, which carries ``display_300x250_image`` / ``_html`` / ``_generative`` and
    a ``display_336x280`` the map lacked. The dimensions are in the data.

    An entry the SDK cannot read is DROPPED with a warning rather than raising, the same
    choice ``format_resolver.format_identity_or_none`` makes about the same arm and for the
    same reason: this runs inside ``_create_media_buy_impl``'s auto-generation, where one
    unusable row must not refuse the buy.
    """
    placeholders: list[dict[str, Any]] = []
    for entry in formats or []:
        try:
            # Addressed first (``format_resolver.upgraded_reference``): the SDK upgrades a
            # size-encoded id only for the reference agent and recognizes it by a partial
            # URL canonicalization, so a stored respelling (a trailing root-label dot, a dot
            # segment, the agent at another path) produced no placeholder.
            upgraded = upgraded_reference(entry)
        except (ValidationError, ValueError, TypeError, AttributeError):
            logger.warning("Unusable stored format reference, ignored: %r", entry)
            continue

        if upgraded.width and upgraded.height:
            placeholders.append(gam_placeholder(upgraded.width, upgraded.height))
        else:
            logger.warning(
                "Format reference %r states no dimensions and none derive from its id, so it "
                "contributes no GAM creative placeholder.",
                upgraded.id,
            )
    return placeholders


def _one_per_slot(placeholders: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """*placeholders* with each distinct slot kept once, in declared order.

    Two declarations reaching the same size is ordinary -- ``display_728x90_image`` and a
    picker-parameterized ``display_image`` at 728x90 are one slot -- and emitting it twice
    tells GAM to wait for two creatives there, since ``expected_creative_count`` is 1 per
    placeholder. That is the "X out of Y expected" state ``managers/orders.py`` already
    filters for on the media-buy side.
    """
    by_slot: dict[tuple[int, int, bool], dict[str, Any]] = {}
    for placeholder in placeholders:
        by_slot.setdefault(
            (placeholder["width"], placeholder["height"], placeholder["is_native"]),
            placeholder,
        )
    return list(by_slot.values())


def product_gam_slots(formats: Any, format_options: Any) -> list[dict[str, Any]]:
    """The distinct GAM slots a product's two format arms STATE, and nothing invented.

    THE CANONICAL ARM ANSWERS WHEN IT STATES A SIZE. ``core/product-format-declaration.json``
    makes ``format_options[]`` "the closed set of accepted formats for this product" and says
    legacy named formats "MUST be normalized to canonical declarations before comparison", so
    the two arms are not unioned -- a product declaring one shape on both arms would
    otherwise get that slot counted twice.

    The deprecated arm is consulted when the canonical one yields nothing, which covers a
    legacy-only product AND a canonical declaration stating only a range. Falling through
    rather than stopping is the deliberate choice: a derived size an operator can correct is
    more use than none, and the one product this reads oddly for -- a canonical video range
    beside a legacy display size -- is mis-authored either way.

    EMPTY IS A REAL ANSWER and the caller decides what it means, which is why the seeding
    default lives in ``src.adapters.gam.product_config`` and not here. A product whose
    declarations state no slot genuinely states none; the config seeder answers with a
    correctable default because ``validate_config`` refuses a config with no placeholder,
    while ``gam_inventory_service``'s ad-unit scorer must score on NO size signal rather than
    on an invented 300x250 that would match real inventory.
    """
    return declared_gam_slots(product_declarations(format_options)) or _one_per_slot(_legacy_placeholders(formats))
