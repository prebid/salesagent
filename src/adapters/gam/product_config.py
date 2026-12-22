"""GAM's product configuration: its creative slots, the defaults a product is seeded with, and the check a booking runs.

A product's ``implementation_config`` is untyped JSON until the products-and-inventory step types
it (docs/design/ad-server-boundary.md, "Typed product configuration"). Core reaches this through
the adapter: ``Adapter.default_product_config``, ``Adapter.validate_product_config`` and
``Adapter.creative_slot_sizes``.
"""

import json
import logging
from collections.abc import Iterable, Sequence
from typing import Any

from src.core.format_satisfaction import product_declarations
from src.core.format_slots import declaration_sizes, legacy_sizes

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
    """The distinct GAM slots *declarations* state: a native slot for a native kind, else its fixed sizes.

    The CANONICAL arm, read as a first-class input. ``format_kind`` is the identity every
    layer of this seller shares, and ``core/product-format-declaration.json`` (AdCP) makes
    ``params`` the per-kind canonical schema, so a slot size is stated there.

    TWO CALLERS, TWO DIFFERENT PINNED CLASSES, read by attribute for the reason
    :func:`format_slots.declaration_sizes` states: the product seeder hands it
    ``ProductFormatDeclaration`` arms (via :func:`product_declarations`), and the GAM order
    manager hands it ``PackageFormatSnapshot`` arms off a package's recorded
    ``formats_to_provide`` (``salesagent-ol033.8``).

    A native kind is GAM's 1x1 native slot, whose creative template decides the rendered size;
    every other kind contributes the fixed sizes it states (:func:`format_slots.declaration_sizes`),
    and a kind stating only a range contributes none. DEDUPLICATED, because two declarations
    reaching one size are one slot: see :func:`_one_per_slot`.
    """
    slots: list[dict[str, Any]] = []
    for declaration in declarations:
        kind = str(declaration.format_kind)
        if gam_format_family(kind) == "native":
            slots.append(gam_placeholder(1, 1, is_native=True))
            continue

        sizes = declaration_sizes(declaration)
        if sizes:
            slots.extend(gam_placeholder(width, height) for width, height in sizes)
            continue

        logger.warning(
            "Format declaration of kind %r states no fixed slot size, so it contributes no GAM creative placeholder.",
            kind,
        )
    return _one_per_slot(slots)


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


def product_gam_slots(
    formats: Iterable[object] | None, format_options: Iterable[object] | None
) -> list[dict[str, Any]]:
    """The distinct GAM slots a product's two format arms STATE, and nothing invented.

    The canonical arm answers when it yields a slot, and the deprecated arm is read only when
    it yields none, as :func:`format_slots.product_slot_sizes` reads them; GAM adds its native
    slot for a native kind. EMPTY IS A REAL ANSWER and the caller decides what it means, which
    is why the seeding default lives in :func:`_creative_placeholders` and not here: the config
    seeder answers with a correctable default because ``validate_config`` refuses a config with
    no placeholder, while ``gam_inventory_service``'s ad-unit scorer must score on NO size
    signal rather than on an invented 300x250 that would match real inventory.
    """
    return declared_gam_slots(product_declarations(format_options)) or _one_per_slot(
        gam_placeholder(width, height) for width, height in legacy_sizes(formats)
    )


#: The slot a product gets when no declaration it carries states one. ``validate_config``
#: below refuses a config with no placeholder, and this function SEEDS a config an operator
#: edits afterwards, so it answers with a default rather than refusing.
_FALLBACK_SIZE = (300, 250)


def _creative_placeholders(
    formats: Sequence[object] | None, format_options: Iterable[object] | None
) -> list[dict[str, Any]]:
    """The GAM creative placeholders to SEED a product's implementation_config with."""
    placeholders = product_gam_slots(formats, format_options)
    if placeholders:
        return placeholders

    logger.warning(
        "No format declaration this product carries states a GAM slot size; seeding the "
        "%dx%d default, which an operator must correct if the product's creatives are a "
        "different size.",
        *_FALLBACK_SIZE,
    )
    return [gam_placeholder(*_FALLBACK_SIZE)]


class GAMProductConfigService:
    """Handles GAM-specific product configuration management."""

    @staticmethod
    def generate_default_config(
        delivery_type: str,
        formats: Sequence[object] | None = None,
        *,
        format_options: Iterable[object] | None = None,
    ) -> dict[str, Any]:
        """Generate default GAM implementation config based on product delivery type.

        Args:
            delivery_type: "guaranteed" or "non_guaranteed"
            formats: the product's deprecated ``format_ids`` arm, as the stored entries
                (``{agent_url, id, width?, height?, duration_ms?}``), as the validated
                references a converted product carries, or as bare id strings. Pass the
                references whenever there are any: a bare id drops the width and height an
                entry stores, and an id like ``display_image`` encodes none to derive.
            format_options: the product's canonical ``format_options`` arm, as the stored
                documents or as the pinned union's validated arms. Untyped for the reason
                ``format_satisfaction.product_declarations`` states: this is reached from an
                ORM row and from a converted product, and that function is what reconciles
                the two shapes.

        Returns:
            Dictionary of GAM implementation config with sensible defaults
        """
        # Base configuration shared across all types
        base_config = {
            "cost_type": "CPM",
            "creative_rotation_type": "EVEN",
            "primary_goal_unit_type": "IMPRESSIONS",
            "include_descendants": True,
        }

        # Delivery-type-specific defaults
        if delivery_type == "guaranteed":
            base_config.update(
                {
                    "line_item_type": "STANDARD",
                    "priority": 6,
                    "primary_goal_type": "LIFETIME",  # the only goal type GAM accepts on STANDARD
                    "delivery_rate_type": "EVENLY",
                    "non_guaranteed_automation": "manual",  # Guaranteed always manual
                }
            )
        else:  # non_guaranteed
            base_config.update(
                {
                    "line_item_type": "PRICE_PRIORITY",
                    "priority": 10,
                    "primary_goal_type": "NONE",
                    "delivery_rate_type": "AS_FAST_AS_POSSIBLE",
                    "creative_rotation_type": "OPTIMIZED",
                    "non_guaranteed_automation": "confirmation_required",  # Safe default
                }
            )

        base_config["creative_placeholders"] = _creative_placeholders(formats, format_options)

        return base_config

    @staticmethod
    def validate_config(config: dict[str, Any]) -> tuple[bool, str | None]:
        """Validate GAM implementation config for required fields.

        Args:
            config: GAM implementation configuration dictionary

        Returns:
            Tuple of (is_valid, error_message)
        """
        if not config:
            return False, "implementation_config is required for GAM products"

        # Required fields
        required_fields = ["priority", "creative_placeholders"]

        for field in required_fields:
            if field not in config:
                return False, f"Missing required GAM field: {field}"

        # Validate priority range
        priority = config.get("priority")
        if not isinstance(priority, int) or priority < 1 or priority > 16:
            return False, "priority must be an integer between 1 and 16"

        # Validate line item type (optional - if not provided, will be auto-selected based on pricing)
        if "line_item_type" in config:
            valid_line_item_types = ["STANDARD", "SPONSORSHIP", "NETWORK", "BULK", "PRICE_PRIORITY", "HOUSE"]
            if config.get("line_item_type") not in valid_line_item_types:
                return False, f"line_item_type must be one of: {', '.join(valid_line_item_types)}"

        # Validate creative placeholders
        placeholders = config.get("creative_placeholders", [])
        if not placeholders:
            return False, "At least one creative placeholder is required"

        for placeholder in placeholders:
            if "width" not in placeholder or "height" not in placeholder:
                return False, "Creative placeholders must have width and height"

        # Warn if no inventory targeting specified (will use network root as fallback)
        has_inventory_targeting = config.get("targeted_ad_unit_ids") or config.get("targeted_placement_ids")
        if not has_inventory_targeting:
            logger.warning(
                "No inventory targeting specified (targeted_ad_unit_ids or targeted_placement_ids). "
                "Will use network root ad unit as fallback."
            )

        return True, None

    @staticmethod
    def parse_form_config(form_data) -> dict[str, Any]:
        """Parse GAM configuration form data into implementation_config format.

        Args:
            form_data: Flask request.form object (ImmutableMultiDict)

        Returns:
            Parsed implementation_config dictionary
        """
        config = {}

        # Basic line item settings
        config["line_item_type"] = form_data.get("line_item_type", "STANDARD")
        priority = form_data.get("priority", "8")
        config["priority"] = int(priority) if priority else 8
        config["cost_type"] = form_data.get("cost_type", "CPM")

        # Delivery settings
        config["creative_rotation_type"] = form_data.get("creative_rotation_type", "EVEN")
        config["delivery_rate_type"] = form_data.get("delivery_rate_type", "EVENLY")
        config["primary_goal_type"] = form_data.get("primary_goal_type", "DAILY")
        config["primary_goal_unit_type"] = form_data.get("primary_goal_unit_type", "IMPRESSIONS")

        # Automation settings
        config["non_guaranteed_automation"] = form_data.get("non_guaranteed_automation", "confirmation_required")

        # Inventory targeting
        ad_unit_ids_text = form_data.get("targeted_ad_unit_ids", "").strip()
        if ad_unit_ids_text:
            config["targeted_ad_unit_ids"] = [id.strip() for id in ad_unit_ids_text.split("\n") if id.strip()]

        placement_ids_text = form_data.get("targeted_placement_ids", "").strip()
        if placement_ids_text:
            config["targeted_placement_ids"] = [id.strip() for id in placement_ids_text.split("\n") if id.strip()]

        config["include_descendants"] = "include_descendants" in form_data

        # Creative placeholders (arrays)
        widths = form_data.getlist("placeholder_width[]")
        heights = form_data.getlist("placeholder_height[]")
        counts = form_data.getlist("placeholder_count[]")
        is_natives = form_data.getlist("placeholder_is_native[]")

        placeholders = []
        for i in range(len(widths)):
            placeholders.append(
                {
                    "width": int(widths[i]),
                    "height": int(heights[i]),
                    "expected_creative_count": int(counts[i]) if i < len(counts) else 1,
                    "is_native": str(i) in is_natives,  # Checkboxes send index as value
                }
            )
        config["creative_placeholders"] = placeholders

        # Frequency caps (arrays)
        cap_max_imps = form_data.getlist("cap_max_impressions[]")
        cap_time_units = form_data.getlist("cap_time_unit[]")
        cap_time_ranges = form_data.getlist("cap_time_range[]")

        if cap_max_imps:
            frequency_caps = []
            for i in range(len(cap_max_imps)):
                frequency_caps.append(
                    {
                        "max_impressions": int(cap_max_imps[i]),
                        "time_unit": cap_time_units[i] if i < len(cap_time_units) else "DAY",
                        "time_range": int(cap_time_ranges[i]) if i < len(cap_time_ranges) else 1,
                    }
                )
            config["frequency_caps"] = frequency_caps

        # Competition & exclusions
        comp_labels = form_data.get("competitive_exclusion_labels", "").strip()
        if comp_labels:
            config["competitive_exclusion_labels"] = [
                label.strip() for label in comp_labels.split(",") if label.strip()
            ]

        # Custom targeting keys (JSON)
        custom_targeting = form_data.get("custom_targeting_keys", "{}").strip()
        if custom_targeting and custom_targeting != "{}":
            try:
                config["custom_targeting_keys"] = json.loads(custom_targeting)
            except json.JSONDecodeError:
                logger.warning("Invalid JSON in custom_targeting_keys, skipping")

        # Advanced settings
        config["environment_type"] = form_data.get("environment_type", "BROWSER")

        discount_type = form_data.get("discount_type")
        if discount_type:
            config["discount_type"] = discount_type
            discount_value = form_data.get("discount_value")
            if discount_value:
                config["discount_value"] = float(discount_value)

        config["allow_overbook"] = "allow_overbook" in form_data
        config["skip_inventory_check"] = "skip_inventory_check" in form_data
        config["disable_viewability_avg_revenue_optimization"] = (
            "disable_viewability_avg_revenue_optimization" in form_data
        )

        # Video settings
        if config["environment_type"] == "VIDEO_PLAYER":
            companion = form_data.get("companion_delivery_option")
            if companion:
                config["companion_delivery_option"] = companion

            video_duration = form_data.get("video_max_duration")
            if video_duration:
                config["video_max_duration"] = int(video_duration) * 1000  # Convert seconds to milliseconds

            skip_offset = form_data.get("skip_offset")
            if skip_offset:
                config["skip_offset"] = int(skip_offset) * 1000  # Convert seconds to milliseconds

        # Native settings
        native_style = form_data.get("native_style_id")
        if native_style:
            config["native_style_id"] = native_style

        # Team IDs
        team_ids = form_data.get("applied_team_ids", "").strip()
        if team_ids:
            config["applied_team_ids"] = [id.strip() for id in team_ids.split(",") if id.strip()]

        return config
