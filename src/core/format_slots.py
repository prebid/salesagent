"""The creative slot sizes a product's format declarations state, whatever ad server serves them.

A slot is a fixed ``(width, height)``. The canonical arm (``format_options[]``) answers when it
states a size; the deprecated arm (``format_ids[]``) is read only when it states none. An ad
server with slots of its own adds them on top (GAM's native slot, ``src/adapters/gam/product_config``);
``AdServerAdapter.creative_slot_sizes`` is the question core asks.
"""

import logging
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from src.core.format_resolver import upgraded_reference
from src.core.format_satisfaction import declared_size_mode, product_declarations

logger = logging.getLogger(__name__)

#: A slot's ``(width, height)``.
Size = tuple[int, int]


def declaration_sizes(declaration: Any) -> list[Size]:
    """The fixed sizes one declaration states, read by ATTRIBUTE; none when it states only a range.

    THE DIMENSIONS are :func:`format_satisfaction.declared_size_mode`'s, the reading the creative
    reader takes too: a fixed ``width``/``height`` or ``sizes[]`` (a declaration accepting several
    fixed sizes is several slots). A declaration stating only a RANGE -- ``min_width``/``max_width``
    on ``image``, ``video_hosted`` and ``video_vast`` -- yields none: a range is not a slot size,
    and picking an endpoint would be an invention. Each caller decides what no slot means for it.

    ``Any`` because two sibling pinned classes arrive here: a product's
    ``ProductFormatDeclaration`` arms (through :func:`product_declarations`) and a package's
    ``PackageFormatSnapshot`` arms. Re-validating one into the other is the class confusion that
    once answered INTERNAL_ERROR for every product of a tenant (``salesagent-1d5z4``); both answer
    the attributes read here. ``int()`` because the pinned params generate scalar wrappers over
    ``int`` (``adcp.types._scalar.ScalarInt``).
    """
    sizes, _ranges = declared_size_mode(declaration)
    return [(int(size.width), int(size.height)) for size in sizes]


def legacy_sizes(formats: Any) -> list[Size]:
    """The slots a product's deprecated ``format_ids[]`` imply.

    ONE call answers both halves of the question. ``upgrade_legacy_format_id`` (through
    ``format_resolver.upgraded_reference``, which canonically addresses the entry) keeps the
    width and height a stored entry CARRIES (the format picker emits
    ``{agent_url, id: "display_image", width, height}`` for a parameterized selection) and
    derives them from the id when the entry states none (``display_728x90_image`` -> 728x90).
    It accepts the entry as a document, a model or a bare string (``Any`` for that reason), so
    the storage patterns need no branch here. The dimensions are in the data: no table of ids is kept.

    An entry the SDK cannot read is DROPPED with a warning rather than raising, the same choice
    ``format_resolver.format_identity_or_none`` makes about the same arm: this runs inside a
    buy's auto-configuration and the pricing of a catalogue, where one unusable row must not
    refuse the rest.
    """
    sizes: list[Size] = []
    for entry in formats or []:
        try:
            # Addressed first (``format_resolver.upgraded_reference``): the SDK upgrades a
            # size-encoded id only for the reference agent and recognizes it by a partial
            # URL canonicalization, so a stored respelling (a trailing root-label dot, a dot
            # segment, the agent at another path) produced no slot.
            upgraded = upgraded_reference(entry)
        except (ValidationError, ValueError, TypeError, AttributeError):
            logger.warning("Unusable stored format reference, ignored: %r", entry)
            continue

        if upgraded.width and upgraded.height:
            sizes.append((int(upgraded.width), int(upgraded.height)))
        else:
            logger.warning(
                "Format reference %r states no dimensions and none derive from its id, so it states no slot.",
                upgraded.id,
            )
    return sizes


def product_slot_sizes(formats: Iterable[object] | None, format_options: Iterable[object] | None) -> list[Size]:
    """The distinct slots a product's two format arms STATE, in declared order, and nothing invented.

    THE CANONICAL ARM ANSWERS WHEN IT STATES A SIZE. ``core/product-format-declaration.json``
    makes ``format_options[]`` "the closed set of accepted formats for this product" and says
    legacy named formats "MUST be normalized to canonical declarations before comparison", so
    the two arms are not unioned. The deprecated arm is consulted when the canonical one yields
    nothing, which covers a legacy-only product AND a canonical declaration stating only a
    range. EMPTY IS A REAL ANSWER, and the caller decides what it means.
    """
    declared = [size for declaration in product_declarations(format_options) for size in declaration_sizes(declaration)]
    return list(dict.fromkeys(declared or legacy_sizes(formats)))
