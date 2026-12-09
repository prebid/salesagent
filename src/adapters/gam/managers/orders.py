"""
GAM Orders Manager

Handles order creation, management, status checking, and lifecycle operations
for Google Ad Manager orders.
"""

import logging
import math
from builtins import ExceptionGroup
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, NotRequired, TypedDict

from adcp.types.domains.core.format_id import FormatReferenceStructuredObject as LibraryFormatId
from googleads import ad_manager
from googleads.common import ZeepServiceProxy
from pydantic import ValidationError
from rich.markup import escape

from src.adapters.gam.creative_plan import placed_sizes, placeholder_sizes
from src.adapters.gam.pricing_compatibility import PricingCompatibility
from src.adapters.gam.utils.error_handler import map_gam_exception
from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.adapters.gam.utils.timeout_handler import timeout
from src.adapters.gam_implementation_config_schema import GamBookingSettings
from src.core.errors.details import CapabilityRefusalDetails
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPGoneError,
    AdCPInternalError,
    AdCPLineItemError,
    AdCPNotFoundError,
    AdCPSalesAgentError,
)
from src.core.helpers.pricing_helpers import impressions_for_budget, unit_price
from src.core.schemas import Format, MediaPackage
from src.core.traffic_carrier import CreativesByPackage, CreativeToTraffic
from src.core.utils.frequency_cap import suppress_cooldown_minutes

logger = logging.getLogger(__name__)

# The two GAM line item statuses that mean "paused". The second is a paused line item whose
# reserved inventory GAM has released.
_PAUSED_STATUSES = frozenset({"PAUSED", "PAUSED_INVENTORY_RELEASED"})

# The GAM line item statuses of a line item that serves or will serve when its flight starts.
# A line item that is not paused is not always one of these: INACTIVE, DRAFT,
# PENDING_APPROVAL, COMPLETED and ARCHIVED are not paused and do not serve.
_RUNNING_STATUSES = frozenset({"READY", "DELIVERING", "DELIVERY_EXTENDED"})

# Line item type constants for GAM automation
GUARANTEED_LINE_ITEM_TYPES = {"STANDARD", "SPONSORSHIP"}
NON_GUARANTEED_LINE_ITEM_TYPES = {"NETWORK", "BULK", "PRICE_PRIORITY", "HOUSE"}


def read_product_settings(
    stored_config: Mapping[str, Any], package: MediaPackage, log: Callable[[str], None]
) -> GamBookingSettings:
    """The typed settings of a product's stored ``implementation_config``, or the misconfiguration one of them is.

    A product's ``implementation_config`` is checked against no schema when it is written, so
    this read through ``GamBookingSettings`` is the first code that sees a hand-typed value.
    One a setting's type refuses (``pydantic.ValidationError``) is a seller misconfiguration,
    which the buyer cannot fix: CONFIGURATION_ERROR, terminal, with no ``details``
    (``docs/snippets/compliance-error-codes.mdx`` § CONFIGURATION_ERROR @ 3.2.7; ungraded at
    3.2.7). ``error.field`` names the first refused setting's key. ``core/error.json`` @ 3.2.7
    defines ``field`` as the "Field path associated with the error in JSONPath-lite format"
    and does not say which document the path is in. § CONFIGURATION_ERROR asks for the key in
    ``error.message``; this seller sends it in ``field`` because no raise site authors a
    message (``AdServerAdapter._require_config`` does the same for adapter configuration).
    What was refused goes to the seller's log with its product and package.
    """
    try:
        return GamBookingSettings.model_validate(stored_config)
    except ValidationError as exc:
        refused = "; ".join(
            f"{error['loc'][0]}={error['input']!r} ({error['msg']})" for error in exc.errors(include_url=False)
        )
        log(
            f"[red]Error: product '{package.product_id}' (package '{package.package_id}') stores a "
            f"setting GAM cannot take: {escape(refused)}[/red]"
        )
        raise AdCPConfigurationError(field=str(exc.errors()[0]["loc"][0]), internal_detail=exc) from exc


class GamCreativePlaceholder(TypedDict):
    """One GAM ``CreativePlaceholder`` as this seller sends it (Ad Manager API v202602).

    A dict, because Google's SOAP client takes one. A placeholder that states no
    ``creativeSizeType`` is one a format placed with a creative template of its own.
    """

    size: dict[str, Any]
    expectedCreativeCount: int
    creativeSizeType: NotRequired[str]
    creativeTemplateId: NotRequired[int]


def _gam_placeholder(slot: dict[str, Any]) -> GamCreativePlaceholder:
    """One GAM ``creativePlaceholder`` from a slot in this seller's own vocabulary.

    The slot shape -- ``{width, height, expected_creative_count, is_native}`` -- is what
    ``gam_product_config_service`` produces, both when it SEEDS a product's
    ``implementation_config["creative_placeholders"]`` and when it reads a format
    declaration's params. One translation serves both, which is what keeps a seeded slot and
    a declared slot from reaching GAM in two different shapes: the conversion used to be
    inline in the ``implementation_config`` fallback only, so the declaration path had no
    way to reuse it.

    ``creativeSizeType`` is GAM's, and the native row of
    ``gam_product_config_service._GAM_FAMILY_BY_KIND`` is where ``is_native`` is decided --
    a native line item takes a 1x1 slot and lets its creative template size the render.
    """
    return {
        "size": {"width": slot["width"], "height": slot["height"]},
        "expectedCreativeCount": slot.get("expected_creative_count", 1),
        "creativeSizeType": "NATIVE" if slot.get("is_native") else "PIXEL",
    }


def _line_item_flight(start_time: datetime, end_time: datetime, time_zone: str) -> dict[str, Any]:
    """A line item's flight, written in the network's time zone.

    GAM requires ``startDateTime`` to be in the future, so a start that is not (an "asap"
    buy, a buy approved after its start) starts ``IMMEDIATELY``, with no ``startDateTime``.

    Ceiling: the comparison reads this server's clock as the line item is built. A start a
    few seconds ahead of that moment is sent as an explicit ``startDateTime`` and can have
    passed by the time GAM receives it, and GAM then refuses it. A margin would close that
    window at the cost of starting such a buy early by the margin.
    """
    flight: dict[str, Any] = {"endDateTime": format_datetime_for_gam(end_time, time_zone)}
    if start_time <= datetime.now(UTC):
        flight["startDateTimeType"] = "IMMEDIATELY"
    else:
        flight["startDateTime"] = format_datetime_for_gam(start_time, time_zone)
    return flight


def _legacy_format_placeholder(
    format_id_obj: LibraryFormatId,
    package: MediaPackage,
    impl_config: dict[str, Any],
    tenant_id: str | None,
    log: Callable[[str], None],
) -> GamCreativePlaceholder:
    """The GAM placeholder for one of a package's deprecated ``format_ids``, read off the format it resolves to."""
    from src.core.format_resolver import format_display as spell_format
    from src.core.format_resolver import format_id_identity, get_format

    # Validate format types against product supported types
    supported_format_types = impl_config.get("supported_format_types", ["display", "video", "native"])

    # format_id_obj is a FormatId object with agent_url and id fields
    # Extract the ID string and agent_url for format lookup
    format_id_str = format_id_obj.id
    agent_url = format_id_obj.agent_url

    # How this format is spelled in every refusal below, asked of the ONE
    # renderer rather than rebuilt here. The local f-string this replaces
    # joined the RAW agent_url, so a canonical URL with an empty path --
    # which the canonicalization leaves ending in "/" -- rendered
    # "https://x.org//display_300x250" in the capability refusals at the
    # bottom of this loop, spelled differently from the identity the request
    # was actually compared on. ``format_display``'s docstring exists to make
    # one format spell the same way in every refusal; shadowing its name with
    # a different rule in this file defeated that (audit P3).
    format_display = spell_format(format_id_identity(format_id_obj))

    try:
        # Pass product_id (not package_id) to enable format_overrides lookup
        product_id_for_format = package.product_id if hasattr(package, "product_id") else package.package_id
        format_obj = get_format(
            format_id_str, agent_url=agent_url, tenant_id=tenant_id, product_id=product_id_for_format
        )
    except (AdCPNotFoundError, AdCPAdapterError):
        # Already typed by get_format. Re-raise rather than flatten:
        # wrapping it in a builtin cost the buyer the very code that
        # says whether the format is unknown or the agent is down.
        log(f"[red]Error: format lookup failed for '{format_display}'[/red]")
        raise

    _refuse_legacy_format_type(
        _legacy_format_type(format_obj), supported_format_types, str(format_display), package.package_id, log
    )

    # Check if format has GAM-specific config
    platform_cfg = format_obj.platform_config or {}
    gam_cfg = platform_cfg.get("gam", {})
    placeholder_cfg = gam_cfg.get("creative_placeholder", {})

    # Check for GAM custom creative template (1x1 placeholder)
    if "creative_template_id" in placeholder_cfg:
        log(f"  Custom template placeholder: 1x1 with template_id={placeholder_cfg['creative_template_id']}")
        # Use 1x1 placeholder with custom template
        return {
            "expectedCreativeCount": 1,
            "size": {"width": 1, "height": 1, "isAspectRatio": False},
            "creativeTemplateId": placeholder_cfg["creative_template_id"],
        }

    width, height, creative_size_type = _legacy_format_dimensions(
        format_obj, format_id_obj, format_id_str, placeholder_cfg, log
    )
    if not (width and height):
        # For formats without dimensions
        error_msg = (
            f"Format '{format_display}' has no width/height configuration for GAM. "
            f"For parameterized formats like 'display_image', specify width/height in the FormatId "
            f"(e.g., {{'id': 'display_image', 'width': 300, 'height': 250}}), "
            f"or add 'platform_config.gam.creative_placeholder' to the format definition."
        )
        log(f"[red]Error: {error_msg}[/red]")
        raise AdCPConfigurationError()

    # Log video-specific info
    if "video" in format_id_str.lower():
        aspect_ratio = format_obj.requirements.get("aspect_ratio", "unknown") if format_obj.requirements else "unknown"
        log(f"  Video placeholder: {width}x{height} ({aspect_ratio} aspect ratio)")
    return {
        "expectedCreativeCount": 1,
        "size": {"width": width, "height": height},
        "creativeSizeType": creative_size_type,
    }


def _legacy_format_type(format_obj: Format) -> str:
    """The creative family of a resolved deprecated format: the pinned SDK removed Format.type, so read off its id."""
    fid_str = format_obj.format_id.id if hasattr(format_obj.format_id, "id") else str(format_obj.format_id)
    if "video" in fid_str:
        return "video"
    if "native" in fid_str:
        return "native"
    if "audio" in fid_str:
        return "audio"
    return "display"


def _refuse_legacy_format_type(
    format_type_str: str,
    supported_format_types: list[str],
    format_display: str,
    package_id: str | None,
    log: Callable[[str], None],
) -> None:
    """Refuse a deprecated format whose family the product does not support, or audio, which GAM cannot place."""
    if format_type_str not in supported_format_types:
        error_msg = (
            f"Format '{format_display}' (type: {format_type_str}) is not supported by product {package_id}. "
            f"Product supports: {', '.join(supported_format_types)}. "
            f"Configure 'supported_format_types' in product implementation_config if this should be supported."
        )
        log(f"[red]Error: {error_msg}[/red]")
        raise AdCPCapabilityNotSupportedError(
            details=CapabilityRefusalDetails(
                capability="format",
                rejected_value=format_display,
                accepted_values=sorted(supported_format_types),
            )
        )

    # Audio formats are not supported in GAM (no creative placeholders)
    if format_type_str == "audio":
        error_msg = (
            f"Audio format '{format_display}' is not supported. "
            f"GAM does not support standalone audio line items. "
            f"Audio can only be used as companion creatives to video ads. "
            f"To deliver audio ads, use a different ad server (e.g., Triton, Kevel) that supports audio."
        )
        log(f"[red]Error: {error_msg}[/red]")
        raise AdCPCapabilityNotSupportedError(
            details=CapabilityRefusalDetails(capability="format", rejected_value=format_display)
        )


def _legacy_format_dimensions(
    format_obj: Format,
    format_id_obj: LibraryFormatId,
    format_id_str: str,
    placeholder_cfg: dict[str, Any],
    log: Callable[[str], None],
) -> tuple[Any, Any, str]:
    """(width, height, creativeSizeType) of a deprecated format; a missing dimension is falsy."""
    # Use platform config if available, otherwise fall back to requirements
    if placeholder_cfg:
        width = placeholder_cfg.get("width")
        height = placeholder_cfg.get("height")
        creative_size_type = placeholder_cfg.get("creative_size_type", "PIXEL")
    else:
        # Fallback to requirements (legacy formats)
        requirements = format_obj.requirements or {}
        width = requirements.get("width")
        height = requirements.get("height")
        # Infer creative size type from format_id name since Format.type was removed in the pinned SDK
        creative_size_type = "NATIVE" if "native" in format_id_str.lower() else "PIXEL"

    # Check FormatId parameters (parameterized formats)
    # The buyer can specify width/height directly in the FormatId object
    if not (width and height):
        width, height = _format_id_dimensions(format_id_obj, log, default=(width, height))

    # Last resort: Try to extract dimensions from format_id (e.g., "display_970x250_image")
    if not (width and height):
        import re

        match = re.search(r"(\d+)x(\d+)", format_id_str)
        if match:
            width = int(match.group(1))
            height = int(match.group(2))
            log(f"  [yellow]Extracted dimensions from format ID: {width}x{height}[/yellow]")
    return width, height, creative_size_type


def _format_id_dimensions(
    format_id_obj: LibraryFormatId, log: Callable[[str], None], *, default: tuple[Any, Any]
) -> tuple[Any, Any]:
    """The width and height a parameterized FormatId states, or *default* when it states not both."""
    # Handle both FormatId objects and dicts (from database JSONB)
    if hasattr(format_id_obj, "width") and hasattr(format_id_obj, "height"):
        if format_id_obj.width and format_id_obj.height:
            log(
                f"  [blue]Using dimensions from FormatId parameters: {format_id_obj.width}x{format_id_obj.height}[/blue]"
            )
            return format_id_obj.width, format_id_obj.height
    elif isinstance(format_id_obj, dict):
        # Fallback for dict format (shouldn't happen after fix, but defensive)
        dict_width = format_id_obj.get("width")
        dict_height = format_id_obj.get("height")
        if dict_width and dict_height:
            log(f"  [blue]Using dimensions from FormatId dict: {int(dict_width)}x{int(dict_height)}[/blue]")
            return int(dict_width), int(dict_height)
    return default


def _fit_to_creatives(
    creative_placeholders: list[GamCreativePlaceholder],
    creatives: Sequence[CreativeToTraffic],
    log: Callable[[str], None],
) -> list[GamCreativePlaceholder]:
    """The placeholders narrowed to the sizes the package's creatives are planned at; built from theirs when there are none.

    The creatives are the carriers core read for the package, and the matching is the plan's
    own (``creative_plan.placed_sizes``), so the line item takes the sizes its creatives are
    created at and no other: one placeholder per size, which keeps GAM from waiting on a
    creative for a size none of them serves. A 1x1 placeholder is a size like any other. When
    no placeholder is one a creative is planned at, they are kept as they are, and the plan
    refuses each creative against them, naming why.
    """
    if not creatives:
        return creative_placeholders
    if not creative_placeholders:
        sizes = dict.fromkeys(size for ctt in creatives for size in ctt.sizes)
        built = [_gam_placeholder({"width": size.width, "height": size.height}) for size in sizes]
        log(f"  [blue]Created {len(built)} placeholders from the package's creative sizes (no format_ids)[/blue]")
        return built
    placed = placed_sizes(creatives, placeholder_sizes(creative_placeholders))
    filtered = [placeholder for placeholder in creative_placeholders if placeholder_sizes([placeholder])[0] in placed]
    if not filtered:
        return creative_placeholders
    if len(filtered) < len(creative_placeholders):
        log(
            f"  [blue]Filtered placeholders from {len(creative_placeholders)} to {len(filtered)} "
            f"by the package's creative sizes[/blue]"
        )
    return filtered


def _naming_native_template(
    placeholders: list[GamCreativePlaceholder], template_id: int | None
) -> list[GamCreativePlaceholder]:
    """*placeholders*, each one typed NATIVE naming *template_id* as its creative template.

    Only a placeholder typed NATIVE takes it (``GAMOrdersManager.line_item_placeholders``
    cites why), and one that already names a template keeps its own: the product's id is
    written first, under the placeholder's keys. A PIXEL placeholder names none. With no
    *template_id* the placeholders are returned as they are.
    """
    if template_id is None:
        return placeholders
    return [
        {"creativeTemplateId": template_id, **placeholder}
        if placeholder.get("creativeSizeType") == "NATIVE"
        else placeholder
        for placeholder in placeholders
    ]


class GAMOrdersManager:
    """Manages Google Ad Manager order operations."""

    @staticmethod
    def _refuse_unsupported_declared_families(package, impl_config: dict[str, Any], log: Callable) -> None:
        """Refuse a package whose RECORDED declarations name a family GAM will not traffic.

        The same gate the deprecated arm has always applied, reached through the canonical
        identifier instead of a guess at one. Two refusals, both already raised on the legacy
        path for the same two facts:

        * AUDIO. GAM has no standalone audio line item -- audio is only a companion to video
          -- so a package declaring an audio kind cannot be placed at all.
        * A FAMILY THE OPERATOR EXCLUDED. ``implementation_config["supported_format_types"]``
          is the product's own statement of what it traffics, and a declaration outside it is
          a configuration disagreement to surface rather than silently place.

        A kind the family table does not classify is NOT refused, and the table says why: GAM
        makes no claim it cannot place a composition contract or a seller-defined ``custom``
        shape, so a refusal would have nothing to cite. Such a declaration simply contributes
        no slot, and the deprecated arm or the product's seeded config answers.

        Raised rather than logged, per ``.claude/rules/patterns/code-patterns.md`` § No Quiet
        Failures: the alternative is a line item whose slot contradicts the creative the
        buyer is about to send.
        """
        from src.services.gam_product_config_service import gam_format_family

        supported = impl_config.get("supported_format_types", ["display", "video", "native"])
        for declaration in package.formats_to_provide or ():
            kind = str(declaration.format_kind)
            family = gam_format_family(kind)
            if family is None:
                continue

            if family == "audio":
                log(
                    f"[red]Error: declared format kind '{kind}' is audio. GAM does not support "
                    f"standalone audio line items; audio can only be a companion to video.[/red]"
                )
                raise AdCPCapabilityNotSupportedError(
                    details=CapabilityRefusalDetails(capability="format", rejected_value=kind)
                )

            if family not in supported:
                log(
                    f"[red]Error: declared format kind '{kind}' is a {family} format, which product "
                    f"{package.package_id} does not support.[/red]"
                )
                raise AdCPCapabilityNotSupportedError(
                    details=CapabilityRefusalDetails(
                        capability="format",
                        rejected_value=kind,
                        accepted_values=sorted(supported),
                    )
                )

    def __init__(self, client_manager, advertiser_id: str | None = None, trafficker_id: str | None = None):
        """Initialize orders manager.

        Args:
            client_manager: GAMClientManager instance
            advertiser_id: GAM advertiser ID (required for order creation operations)
            trafficker_id: GAM trafficker ID (required for order creation operations)
        """
        self.client_manager = client_manager
        self.advertiser_id = advertiser_id
        self.trafficker_id = trafficker_id
        self._update_rollback: ExitStack | None = None

    @contextmanager
    def compensate_updates(self) -> Iterator[None]:
        """Reconcile attempted operational changes if the owning update fails."""
        with ExitStack() as rollback:
            self._update_rollback = rollback
            original: Exception | None = None
            try:
                yield
            except Exception as error:
                original = error
            else:
                rollback.pop_all()
            finally:
                self._update_rollback = None
            if original is not None:
                restoration: Exception | None = None
                try:
                    rollback.close()
                except Exception as error:
                    restoration = error
                if restoration is not None:
                    causes = ExceptionGroup("GAM update compensation failed", [original, restoration])
                    raise AdCPInternalError(internal_detail=causes) from causes
                raise original

    @timeout(seconds=60)  # 1 minute timeout for order creation
    def create_order(
        self,
        order_name: str,
        total_budget: float,
        currency: str = "USD",
        applied_team_ids: list[str] | None = None,
        po_number: str | None = None,
    ) -> str:
        """Create a new GAM order.

        Args:
            order_name: Name for the order
            total_budget: Total budget amount
            currency: Currency code for budget (ISO 4217, default: USD)
            applied_team_ids: Optional list of team IDs to apply
            po_number: Optional PO number

        Returns:
            Created order ID as string

        Raises:
            ValueError: If advertiser_id or trafficker_id not configured
            Exception: If order creation fails
        """
        # Validate required configuration for order creation
        if not self.advertiser_id or not self.trafficker_id:
            raise AdCPConfigurationError()

        # Create Order object
        order = {
            "name": order_name,
            "advertiserId": self.advertiser_id,
            "traffickerId": self.trafficker_id,
            "status": "DRAFT",  # Start as DRAFT - will approve after line items are created
            "totalBudget": {"currencyCode": currency, "microAmount": int(total_budget * 1_000_000)},
            # No startDateTime/endDateTime: GAM derives an order's flight from its line items.
        }

        # Add PO number if provided
        if po_number:
            order["poNumber"] = po_number

        # Add team IDs if configured
        if applied_team_ids:
            order["appliedTeamIds"] = applied_team_ids

        order_service = self.client_manager.get_service("OrderService")
        try:
            created_orders = order_service.createOrders([order])
        except AdCPSalesAgentError:
            # Already classified by a lower layer; that decision stands.
            raise
        except Exception as fault:
            # The ad server refused. Classify the SOAP fault into the code the
            # buyer should act on -- a quota is not a permission problem is not
            # a missing ad unit. The spec's transport-errors.mdx Rule 1:
            # "Translate upstream errors into AdCP error codes. Do not pass
            # through raw upstream errors."
            #
            # Without this the raw googleads fault propagated uncaught to the
            # tool layer, whose catch-all reported SERVICE_UNAVAILABLE for
            # every refusal alike.
            raise map_gam_exception(fault) from fault
        if created_orders:
            order_id = str(created_orders[0]["id"])
            logger.info(f"✓ Created GAM Order ID: {order_id}")
            return order_id
        else:
            # An empty result is an upstream fault, not a bad request.
            raise AdCPAdapterError()

    @timeout(seconds=30)  # 30 seconds timeout for status check
    def get_order_status(self, order_id: str) -> str:
        """Get the status of a GAM order.

        Args:
            order_id: GAM order ID

        Returns:
            Order status string
        """
        try:
            order_service = self.client_manager.get_service("OrderService")
            statement_builder = ad_manager.StatementBuilder()
            statement_builder.Where("id = :orderId")
            statement_builder.WithBindVariable("orderId", int(order_id))
            statement = statement_builder.ToStatement()

            result = order_service.getOrdersByStatement(statement)
            if result and "results" in result and result["results"]:
                order = result["results"][0]
                return order["status"] if "status" in order else "UNKNOWN"
            else:
                return "NOT_FOUND"
        except Exception as e:
            logger.error(f"Error getting order status for {order_id}: {e}")
            return "ERROR"

    @timeout(seconds=120)  # 2 minutes timeout for archiving order
    def archive_order(self, order_id: str) -> bool:
        """Archive a GAM order for cleanup purposes.

        Args:
            order_id: The GAM order ID to archive

        Returns:
            True if archival succeeded, False otherwise
        """
        logger.info(f"Archiving GAM Order {order_id} for cleanup")

        try:
            order_service = self.client_manager.get_service("OrderService")

            # Use ArchiveOrders action
            archive_action = {"xsi_type": "ArchiveOrders"}

            statement_builder = ad_manager.StatementBuilder()
            statement_builder.Where("id = :orderId")
            statement_builder.WithBindVariable("orderId", int(order_id))
            statement = statement_builder.ToStatement()

            result = order_service.performOrderAction(archive_action, statement)

            num_changes = result["numChanges"] if result and "numChanges" in result else 0
            if num_changes > 0:
                logger.info(f"✓ Successfully archived GAM Order {order_id}")
                return True
            else:
                logger.warning(f"No changes made when archiving Order {order_id} (may already be archived)")
                return True  # Consider this successful

        except Exception as e:
            logger.error(f"Failed to archive GAM Order {order_id}: {str(e)}")
            return False

    @timeout(seconds=620)  # 10+ minutes timeout for approving order (with retries)
    def approve_order(self, order_id: str, max_retries: int = 40, poll_interval: int = 15) -> bool:
        """Approve a GAM order after line items have been created.

        GAM requires time to run inventory forecasting on line items before an order
        can be approved. This method will retry if it receives a NO_FORECAST_YET error.

        Per GAM documentation, forecasting can take up to 60 minutes after creating
        new line items. We poll every 15 seconds for up to 10 minutes (40 attempts).

        Args:
            order_id: The GAM order ID to approve
            max_retries: Maximum number of retry attempts for NO_FORECAST_YET errors (default 40)
            poll_interval: Time in seconds between polling attempts (default 15s)

        Returns:
            True if approval succeeded, False otherwise
        """
        import time

        logger.info(f"[APPROVAL] Approving GAM Order {order_id}")

        # Retry logic for NO_FORECAST_YET errors
        for attempt in range(max_retries):
            try:
                order_service = self.client_manager.get_service("OrderService")

                # Try ApproveAndOverbookOrders - allows approval even if forecast shows insufficient inventory
                # This can sometimes work when ApproveOrders fails with NO_FORECAST_YET
                approve_action = {"xsi_type": "ApproveAndOverbookOrders"}

                statement_builder = ad_manager.StatementBuilder()
                statement_builder.Where("id = :orderId")
                statement_builder.WithBindVariable("orderId", int(order_id))
                statement = statement_builder.ToStatement()

                logger.info(f"[APPROVAL] Attempting ApproveAndOverbookOrders for Order {order_id}")
                result = order_service.performOrderAction(approve_action, statement)

                num_changes = result["numChanges"] if result and "numChanges" in result else 0
                if num_changes > 0:
                    logger.info(f"✓ Successfully approved GAM Order {order_id} ({num_changes} changes)")
                    return True
                else:
                    logger.warning(f"No changes made when approving Order {order_id} (may already be approved)")
                    return True  # Consider this successful if already approved

            except Exception as e:
                error_str = str(e)

                # Check if this is a NO_FORECAST_YET error (GAM needs time to run forecasting)
                if "NO_FORECAST_YET" in error_str or "ForecastingError" in error_str:
                    if attempt < max_retries - 1:
                        elapsed_time = (attempt + 1) * poll_interval
                        total_time = max_retries * poll_interval
                        logger.warning(
                            f"[APPROVAL] GAM forecasting not ready for Order {order_id}, "
                            f"retrying in {poll_interval}s (attempt {attempt + 1}/{max_retries}, "
                            f"elapsed: {elapsed_time}s, max: {total_time}s)"
                        )
                        time.sleep(poll_interval)
                        continue  # Retry
                    else:
                        logger.error(
                            f"[APPROVAL] Failed to approve Order {order_id} after {max_retries} attempts "
                            f"({max_retries * poll_interval}s total): "
                            f"GAM forecasting still not ready. Order remains in DRAFT status."
                        )
                        return False
                else:
                    # Other errors - don't retry
                    logger.error(f"Failed to approve GAM Order {order_id}: {error_str}")
                    return False

        # Should not reach here, but just in case
        return False

    @timeout(seconds=120)  # 2 minutes timeout for fetching line items
    def get_order_line_items(self, order_id: str) -> list[dict]:
        """Get all line items associated with an order.

        Args:
            order_id: GAM order ID

        Returns:
            List of line item dictionaries
        """
        try:
            lineitem_service = self.client_manager.get_service("LineItemService")
            statement_builder = ad_manager.StatementBuilder()
            statement_builder.Where("orderId = :orderId")
            statement_builder.WithBindVariable("orderId", int(order_id))
            statement = statement_builder.ToStatement()

            result = lineitem_service.getLineItemsByStatement(statement)
            return result["results"] if result and "results" in result else []
        except Exception as e:
            logger.error(f"Error getting line items for order {order_id}: {e}")
            return []

    def check_order_has_guaranteed_items(self, order_id: str) -> tuple[bool, list[str]]:
        """Check if order has guaranteed line items.

        Args:
            order_id: GAM order ID

        Returns:
            Tuple of (has_guaranteed_items, list_of_guaranteed_types)
        """
        line_items = self.get_order_line_items(order_id)
        guaranteed_types = []

        for line_item in line_items:
            # Zeep CompoundValue objects support bracket access but not .get()
            line_item_type = line_item["lineItemType"] if "lineItemType" in line_item else None
            if line_item_type in GUARANTEED_LINE_ITEM_TYPES:
                guaranteed_types.append(line_item_type)

        return len(guaranteed_types) > 0, guaranteed_types

    def create_order_statement(self, order_id: int):
        """Helper method to create a GAM statement for order filtering.

        Args:
            order_id: GAM order ID as integer

        Returns:
            GAM statement object for order queries
        """
        statement_builder = ad_manager.StatementBuilder()
        statement_builder.Where("orderId = :orderId")
        statement_builder.WithBindVariable("orderId", order_id)
        return statement_builder.ToStatement()

    def line_item_placeholders(
        self,
        package: MediaPackage,
        impl_config: dict[str, Any],
        creatives: Sequence[CreativeToTraffic],
        *,
        tenant_id: str | None,
        log: Callable[[str], None],
    ) -> list[GamCreativePlaceholder]:
        """The ``creativePlaceholders`` the line item for *package* is created with.

        The one computation: ``create_line_items`` writes them, and
        ``GoogleAdManager.validate_media_buy_request`` plans each creative against them
        before anything is written, so the size a creative is refused or created at is the
        size its line item takes. *creatives* are the package's creatives as core read them
        for it, which narrow the placeholders (:func:`_fit_to_creatives`); nothing here reads
        a stored creative.

        A placeholder typed NATIVE names the product's ``native_style_id`` as its creative
        template. The field is read here, through the model that declares it
        (``read_product_settings``), for every package whatever its
        product sells, so a value the type refuses is refused by the pre-booking check, before
        anything is written to GAM. GAM facts are Ad Manager API v202602 (googleads 49.0.0
        defaults to it):

        * ``CreativePlaceholder.creativeTemplateId`` (``xsd:long``) is "The native creative
          template ID", and "only required if creativeSizeType is CreativeSizeType.NATIVE".
        * ``CreativePlaceholder.creativeSizeType``: "By default, the creative's size is
          CreativeSizeType.PIXEL". ``NATIVE`` "must be used with 1x1 size."
        * The id is a creative template's, not a native style's. A ``NativeStyle`` has an
          ``id`` of its own and names its template in ``NativeStyle.creativeTemplateId``, "The
          creative template ID this native style associated with."

        Not probed on a network: whether GAM refuses a NATIVE placeholder that names no
        template. A product that sells a native slot and stores no ``native_style_id`` still
        books one, as it did before the field was read.
        """
        # --- Creative placeholders, canonical arm first ----------------------------
        #
        # THE PACKAGE'S OWN RECORDED CONTRACT ANSWERS BEFORE THE DEPRECATED ARM.
        # ``core/package.json`` calls ``formats_to_provide`` the package's "immutable
        # canonical creative contracts" and says "the live Product is never substituted
        # for the package snapshot", and each snapshot states its slot in ``params``,
        # where width and height are first-class. So this needs no format lookup, no
        # type inference from an id substring, and no regex: it reads what the seller
        # selected when the request was graded.
        #
        # WHY THE PRECEDENCE MATTERS RATHER THAN BEING TIDIER. A canonical-only
        # declaration -- one asserting no ``v1_format_ref`` -- cannot be expressed in
        # ``package.format_ids`` at all, so such a package used to arrive here with an
        # empty legacy arm and fall through to ``impl_config["creative_placeholders"]``
        # at the bottom of this block: the PRODUCT's seeded slot, trafficked for a
        # package whose own declaration may state a different size. That is the one
        # substitution the snapshot exists to prevent.
        #
        # ``declared_gam_slots`` is the same reader that seeds that config, so a
        # declaration reaching GAM through a package and the same declaration reaching
        # it through a seeded product cannot disagree (CLAUDE.md § DRY). A declaration
        # stating only a RANGE, or one of the four kinds GAM has no creative family for,
        # yields no slot -- and then the two branches below answer exactly as before.
        from src.services.gam_product_config_service import declared_gam_slots

        # The operator's gate runs on BOTH arms, which is the reason the kind -> family
        # table exists rather than a bare native check. Letting the canonical arm answer
        # ahead of the deprecated one would otherwise BYPASS this gate for a package
        # carrying both: the check below used to be reachable only inside the
        # ``package.format_ids`` branch, so a dual-armed package would have stopped being
        # gated the moment the snapshot answered first. The gate reads the same way on
        # either arm; what differs is the input, and on this arm it is the kind the seller
        # recorded rather than a substring of a format's name.
        self._refuse_unsupported_declared_families(package, impl_config, log)
        template_id = read_product_settings(impl_config, package, log).native_style_id

        creative_placeholders: list[GamCreativePlaceholder] = [
            _gam_placeholder(slot) for slot in declared_gam_slots(package.formats_to_provide or ())
        ]
        if creative_placeholders:
            log(
                f"  [blue]{len(creative_placeholders)} placeholder(s) from the package's "
                f"recorded format declarations[/blue]"
            )

        if not creative_placeholders and package.format_ids:
            creative_placeholders = [
                _legacy_format_placeholder(format_id_obj, package, impl_config, tenant_id, log)
                for format_id_obj in package.format_ids
            ]

        # Fall back to the PRODUCT's seeded slots only when the package declared none
        # of its own on either arm. ``gam_product_config_service`` seeds them in the
        # same vocabulary ``_gam_placeholder`` translates, which is why this is now one
        # call rather than a second spelling of the same three keys.
        if not creative_placeholders and impl_config.get("creative_placeholders"):
            creative_placeholders.extend(_gam_placeholder(slot) for slot in impl_config["creative_placeholders"])

        if creatives:
            creative_placeholders = _fit_to_creatives(creative_placeholders, creatives, log)
        # No creatives in package - placeholders are optional
        # Allow empty array if no format_ids and no creatives
        elif not creative_placeholders:
            log("  [yellow]No creatives and no format_ids - line item will have no creative placeholders[/yellow]")
        return _naming_native_template(creative_placeholders, template_id)

    @timeout(seconds=300)  # 5 minutes timeout for batch line item creation
    def create_line_items(
        self,
        order_id: str,
        packages: list,
        start_time: datetime,
        end_time: datetime,
        network_time_zone: str,
        products_map: dict[str, Any],
        log_func: Callable | None = None,
        tenant_id: str | None = None,
        order_name: str | None = None,
        package_pricing_info: dict[str, dict] | None = None,
        package_targeting: dict[str, dict] | None = None,
        line_item_name_template: str | None = None,
        creatives_by_package: CreativesByPackage | None = None,
    ) -> list[str]:
        """Create line items for an order.

        Args:
            order_id: GAM order ID
            packages: List of MediaPackage objects (each has targeting_overlay)
            start_time: Flight start datetime
            end_time: Flight end datetime
            network_time_zone: The network's time zone, from ``current_network_time_zone``
            products_map: Map of product_id to product config
            log_func: Optional logging function
            tenant_id: Tenant ID for fetching naming templates
            order_name: Order name for line item naming context
            package_pricing_info: Optional pricing info per package (AdCP PR #88)
                Maps package_id → {pricing_model, rate, currency, is_fixed, bid_price}
            package_targeting: Pre-built GAM targeting dicts per package
                Maps package_id → GAM targeting dict (built by adapter from targeting_overlay
                and the product's custom_targeting_keys)
            creatives_by_package: Each package's creatives as core read them for it, the
                carriers the pre-booking check planned: they narrow each line item's
                placeholders exactly as they did there (``line_item_placeholders``).

        Returns:
            List of created line item IDs

        Raises:
            ValueError: If required configuration missing
            Exception: If line item creation fails
        """
        if not self.advertiser_id or not self.trafficker_id:
            raise AdCPConfigurationError()

        def log(msg):
            if log_func:
                log_func(msg)
            else:
                logger.info(msg)

        # Use pre-loaded naming template or fallback to default
        if not line_item_name_template:
            line_item_name_template = "{product_name}"

        created_line_item_ids: list[str] = []
        # The line item serves from this instant, so its per-day figures are sized from it too. Part
        # of a day counts as a day: rounding down would spread more than was sold over the days served.
        serving_start = max(start_time, datetime.now(UTC))
        flight_duration_days = max(math.ceil((end_time - serving_start) / timedelta(days=1)), 1)

        for package_index, package in enumerate(packages, start=1):
            # Get product-specific configuration
            product = products_map.get(package.package_id)
            impl_config = product.get("implementation_config", {}) if product else {}

            # Get pre-built targeting for this package (built by adapter from targeting_overlay)
            line_item_targeting = {}
            if package_targeting and package.package_id in package_targeting:
                line_item_targeting = package_targeting[package.package_id]

            # Add ad unit/placement targeting from product config
            if impl_config.get("targeted_ad_unit_ids"):
                if "inventoryTargeting" not in line_item_targeting:
                    line_item_targeting["inventoryTargeting"] = {}

                # Validate ad unit IDs are numeric (GAM requires numeric IDs, not codes/names)
                ad_unit_ids = impl_config["targeted_ad_unit_ids"]
                invalid_ids = [id for id in ad_unit_ids if not str(id).isdigit()]
                if invalid_ids:
                    error_msg = (
                        f"Product '{package.package_id}' has invalid ad unit IDs: {invalid_ids}. "
                        f"GAM requires numeric ad unit IDs (e.g., '23312403859'), not ad unit codes or names. "
                        f"\n\nInvalid values found: {', '.join(str(id) for id in invalid_ids)}"
                        f"\n\nTo fix: Update the product's targeted_ad_unit_ids to use numeric IDs from GAM."
                        f"\nFind IDs in GAM Admin UI → Inventory → Ad Units (the numeric ID column)."
                    )
                    log(f"[red]Error: {error_msg}[/red]")
                    raise AdCPConfigurationError()

                line_item_targeting["inventoryTargeting"]["targetedAdUnits"] = [
                    {"adUnitId": ad_unit_id, "includeDescendants": impl_config.get("include_descendants", True)}
                    for ad_unit_id in ad_unit_ids
                ]

            if impl_config.get("targeted_placement_ids"):
                if "inventoryTargeting" not in line_item_targeting:
                    line_item_targeting["inventoryTargeting"] = {}
                line_item_targeting["inventoryTargeting"]["targetedPlacements"] = [
                    {"placementId": placement_id} for placement_id in impl_config["targeted_placement_ids"]
                ]

            # Require inventory targeting - no fallback
            if "inventoryTargeting" not in line_item_targeting or not line_item_targeting["inventoryTargeting"]:
                error_msg = (
                    f"Product '{package.package_id}' is not configured with inventory targeting. "
                    f"GAM requires all line items to target specific ad units or placements. "
                    f"\n\nTo fix this product, add one of the following to implementation_config:"
                    f"\n  - 'targeted_ad_unit_ids': ['your_ad_unit_id'] (list of GAM ad unit IDs)"
                    f"\n  - 'targeted_placement_ids': ['your_placement_id'] (list of GAM placement IDs)"
                    f"\n\nYou can find ad unit IDs in GAM Admin UI → Inventory → Ad Units"
                    f"\n\nFor testing, you can use Mock adapter instead of GAM (set ad_server='mock' on tenant)."
                )
                log(f"[red]Error: {error_msg}[/red]")
                raise AdCPConfigurationError()

            creative_placeholders = self.line_item_placeholders(
                package,
                impl_config,
                (creatives_by_package or {}).get(package.package_id, ()),
                tenant_id=tenant_id,
                log=log,
            )

            # Apply line item naming template
            from src.adapters.gam.utils.constants import GAM_NAME_LIMITS
            from src.adapters.gam.utils.naming import truncate_name_with_suffix
            from src.core.utils.naming import apply_naming_template, build_line_item_name_context

            # Get product name from database for template
            product_name = product.get("product_id", package.name) if product else package.name

            line_item_name_context = build_line_item_name_context(
                order_name=order_name or f"Order {order_id}",
                product_name=product_name,
                package_name=package.name,
                package_index=package_index,
            )
            full_line_item_name = apply_naming_template(line_item_name_template, line_item_name_context)

            # Truncate to GAM's 255-character limit
            line_item_name = truncate_name_with_suffix(
                full_line_item_name, GAM_NAME_LIMITS["max_line_item_name_length"]
            )

            # The package's validated pricing, from the request's selected pricing option
            pricing_info = package_pricing_info.get(package.package_id) if package_pricing_info else None
            if not pricing_info:
                log(f"[red]Error: Package '{package.package_id}' has no pricing information[/red]")
                raise AdCPConfigurationError()
            pricing_model = pricing_info["pricing_model"]
            currency = pricing_info["currency"]
            rate = unit_price(pricing_info)

            # Handle FLAT_RATE → CPD conversion
            # AdCP FLAT_RATE rate = total campaign cost (e.g., $100 for entire campaign)
            # GAM CPD = cost per day (e.g., $10/day for 10-day campaign)
            if pricing_model == "flat_rate":
                cpd_rate = rate / flight_duration_days
                log(f"  FLAT_RATE: ${rate:,.2f} total cost / {flight_duration_days} days → ${cpd_rate:,.2f} CPD")
                cost_type = "CPD"
                cost_per_unit_micro = int(cpd_rate * 1_000_000)
            else:
                # For other pricing models, use rate directly (CPM, CPC, VCPM)
                cost_type = PricingCompatibility.get_gam_cost_type(pricing_model)
                cost_per_unit_micro = int(rate * 1_000_000)
                log(f"  Pricing: {pricing_model.upper()} @ ${rate:,.2f} {currency} → GAM {cost_type}")

            # Type, priority, goal type and unit type are decided first; the goal units
            # follow the planned goal type, from the core's lifetime volume.
            # delivery_type (guaranteed or not) is the product's, separate from fixed vs auction pricing.
            plan = PricingCompatibility.plan_line_item(
                pricing_model,
                is_guaranteed=(product.get("delivery_type") if product else None) == "guaranteed",
                implementation_config=impl_config,
                product_id=product_name,
            )
            goal = {
                "goalType": plan.goal_type,
                "unitType": plan.unit_type,
                "units": PricingCompatibility.goal_units(
                    plan, lifetime_units=package.impressions, flight_days=flight_duration_days
                ),
            }
            log(
                f"  Package pricing: {pricing_model.upper()} @ ${rate:,.2f} {currency} → GAM {cost_type}, "
                f"line_item_type={plan.line_item_type}, priority={plan.priority}, goal={goal}"
            )

            # Build line item object
            line_item = {
                "name": line_item_name,
                "orderId": int(order_id),
                "targeting": line_item_targeting,
                "creativePlaceholders": creative_placeholders,
                "lineItemType": plan.line_item_type,
                "priority": plan.priority,
                "costType": cost_type,
                "costPerUnit": {"currencyCode": currency, "microAmount": cost_per_unit_micro},
                "primaryGoal": goal,
                "creativeRotationType": impl_config.get("creative_rotation_type", "EVEN"),
                "deliveryRateType": impl_config.get("delivery_rate_type", "EVENLY"),
                **_line_item_flight(serving_start, end_time, network_time_zone),
                # No ``status``: it is read-only in GAM and ignored here. A package created
                # paused is paused by ``pause_line_items_created_paused`` once the order is
                # approved, because GAM refuses the action on a line item of a draft order.
            }

            # Add frequency caps - merge buyer's frequency cap with product config
            frequency_caps = []

            # First, add product-level frequency caps from impl_config
            if impl_config.get("frequency_caps"):
                for cap in impl_config["frequency_caps"]:
                    frequency_caps.append(
                        {
                            "maxImpressions": cap["max_impressions"],
                            "numTimeUnits": cap["time_range"],
                            "timeUnit": cap["time_unit"],
                        }
                    )

            # Then, add buyer's frequency cap from package's targeting_overlay if present
            if (
                package.targeting_overlay
                and hasattr(package.targeting_overlay, "frequency_cap")
                and package.targeting_overlay.frequency_cap
            ):
                freq_cap = package.targeting_overlay.frequency_cap
                # Convert the cap's COOLDOWN to GAM's shape.
                # AdCP: suppress (a duration) or the deprecated suppress_minutes
                # GAM: maxImpressions=1, numTimeUnits=X, timeUnit="MINUTE"/"HOUR"/"DAY"
                #
                # Read through the shared helper rather than off ``suppress_minutes``: the pin
                # deprecates that field in favour of ``suppress``, and types it nullable, so a
                # cap sent the preferred way was ignored here and a max_impressions-only cap
                # (valid per the schema's anyOf) raised TypeError comparing None to an int.
                cooldown_minutes = suppress_cooldown_minutes(freq_cap)
                if cooldown_minutes is None:
                    log("Buyer frequency cap carries no cooldown to translate; omitting GAM frequencyCap")
                else:
                    # Determine best GAM time unit (int() cast because the cooldown is a
                    # float and the GAM API expects an int)
                    if cooldown_minutes < 60:
                        time_unit = "MINUTE"
                        num_time_units = int(cooldown_minutes)
                    elif cooldown_minutes < 1440:  # Less than 24 hours
                        time_unit = "HOUR"
                        num_time_units = int(cooldown_minutes // 60)
                    else:
                        time_unit = "DAY"
                        num_time_units = int(cooldown_minutes // 1440)

                    frequency_caps.append(
                        {
                            "maxImpressions": 1,  # Suppress after 1 impression
                            "numTimeUnits": num_time_units,
                            "timeUnit": time_unit,
                        }
                    )
                    log(f"Added buyer frequency cap: 1 impression per {num_time_units} {time_unit.lower()}(s)")

            if frequency_caps:
                line_item["frequencyCaps"] = frequency_caps

            # Add competitive exclusion labels
            if impl_config.get("competitive_exclusion_labels"):
                line_item["effectiveAppliedLabels"] = [
                    {"labelId": label} for label in impl_config["competitive_exclusion_labels"]
                ]

            # Add discount if configured
            if impl_config.get("discount_type") and impl_config.get("discount_value"):
                line_item["discount"] = impl_config["discount_value"]
                line_item["discountType"] = impl_config["discount_type"]

            # Determine environment type - prefer buyer's media_type, fallback to product config
            environment_type = line_item_targeting.get("_media_type_environment")  # From targeting overlay
            if not environment_type:
                environment_type = impl_config.get("environment_type", "BROWSER")

            # Clean up internal field from targeting
            if "_media_type_environment" in line_item_targeting:
                del line_item_targeting["_media_type_environment"]

            # Add video-specific settings
            if environment_type == "VIDEO_PLAYER":
                line_item["environmentType"] = "VIDEO_PLAYER"
                if impl_config.get("companion_delivery_option"):
                    line_item["companionDeliveryOption"] = impl_config["companion_delivery_option"]
                if impl_config.get("video_max_duration"):
                    line_item["videoMaxDuration"] = impl_config["video_max_duration"]
                if impl_config.get("skip_offset"):
                    line_item["videoSkippableAdType"] = "ENABLED"
                    line_item["videoSkipOffset"] = impl_config["skip_offset"]
            else:
                line_item["environmentType"] = environment_type

            # Advanced settings
            if impl_config.get("allow_overbook"):
                line_item["allowOverbook"] = True
            if impl_config.get("skip_inventory_check"):
                line_item["skipInventoryCheck"] = True
            if impl_config.get("disable_viewability_avg_revenue_optimization"):
                line_item["disableViewabilityAvgRevenueOptimization"] = True

            # Creative-level placement targeting (adcp#208)
            # Build creativeTargetings from placement_targeting in impl_config
            if impl_config.get("placement_targeting"):
                creative_targetings = []
                for pt in impl_config["placement_targeting"]:
                    creative_targeting = {
                        "name": pt["targeting_name"],
                        "targeting": pt.get("targeting", {}),
                    }
                    creative_targetings.append(creative_targeting)

                if creative_targetings:
                    line_item["creativeTargetings"] = creative_targetings
                    log(f"Added {len(creative_targetings)} creative targeting rule(s) for placement targeting")

            try:
                line_item_service = self.client_manager.get_service("LineItemService")
                created_line_items = line_item_service.createLineItems([line_item])
                if not created_line_items:
                    # Stop at the first package GAM answers with no line item: the caller
                    # pairs packages with line item ids by position.
                    raise AdCPLineItemError()
                line_item_id = str(created_line_items[0]["id"])
                created_line_item_ids.append(line_item_id)
                log(f"✓ Created LineItem ID: {line_item_id} for {package.name}")
            except Exception as e:
                error_msg = f"Failed to create LineItem for {package.name}: {str(e)}"
                log(f"[red]Error: {error_msg}[/red]")
                log(f"[red]Targeting structure: {line_item_targeting}[/red]")
                raise

        return created_line_item_ids

    @staticmethod
    def _safe_get_nested(obj, *keys, default=None):
        """Safely get nested attribute/dict value from GAM API response.

        Handles both dict and object responses from GAM API.

        Args:
            obj: Dict or object to traverse
            *keys: Keys/attributes to traverse (e.g., 'costPerUnit', 'microAmount')
            default: Default value if key not found

        Returns:
            Value at nested path, or default if not found
        """
        current = obj
        for key in keys:
            if current is None:
                return default
            if isinstance(current, dict):
                current = current.get(key)
            else:
                current = getattr(current, key, None)
            if current is None:
                return default
        return current if current is not None else default

    def update_line_item_budget(
        self, line_item_id: str, new_budget: float, pricing_model: str, currency: str = "USD", max_retries: int = 5
    ) -> bool:
        """Update line item budget in GAM by modifying costPerUnit and primaryGoal.

        Args:
            line_item_id: GAM line item ID
            new_budget: New budget amount
            pricing_model: Pricing model (cpm, cpc, vcpm, flat_rate)
            currency: Currency code (default: USD)
            max_retries: Maximum number of retries for NO_FORECAST_YET errors (default: 5)

        Returns:
            True if update successful, False otherwise
        """
        import time

        for attempt in range(max_retries):
            try:
                line_item_service = self.client_manager.get_service("LineItemService")

                # Get current line item
                statement_builder = ad_manager.StatementBuilder()
                statement_builder.Where("id = :lineItemId")
                statement_builder.WithBindVariable("lineItemId", int(line_item_id))
                statement = statement_builder.ToStatement()

                result = line_item_service.getLineItemsByStatement(statement)
                line_items = result["results"] if result and "results" in result else []

                if not line_items:
                    logger.error(f"Line item {line_item_id} not found in GAM")
                    return False

                line_item = line_items[0]

                # Calculate new goal units based on pricing model
                # Budget = (costPerUnit / 1000) * goal_units for CPM
                # Budget = costPerUnit * goal_units for CPC
                # Use helper function to handle both dict and object responses from GAM API
                current_cost_per_unit_micro = self._safe_get_nested(line_item, "costPerUnit", "microAmount", default=0)
                current_cost_per_unit = float(current_cost_per_unit_micro) / 1_000_000

                if current_cost_per_unit <= 0:
                    logger.error(f"Invalid costPerUnit for line item {line_item_id}: {current_cost_per_unit}")
                    return False

                # Calculate new goal units based on pricing model
                if pricing_model in ["cpm", "vcpm"]:
                    # CPM/VCPM: budget = (rate / 1000) * impressions → impressions = budget / (rate / 1000)
                    new_goal_units = impressions_for_budget(new_budget, current_cost_per_unit)
                elif pricing_model == "cpc":
                    # CPC: budget = rate * clicks → clicks = budget / rate
                    new_goal_units = int(new_budget / current_cost_per_unit)
                elif pricing_model == "flat_rate":
                    # FLAT_RATE: Keep existing goal units (100% for sponsorship)
                    new_goal_units = self._safe_get_nested(line_item, "primaryGoal", "units", default=100)
                else:
                    logger.error(f"Unsupported pricing model for budget update: {pricing_model}")
                    return False

                # Update line item (works for both dict and object)
                if isinstance(line_item, dict):
                    line_item["primaryGoal"]["units"] = new_goal_units
                else:
                    line_item.primaryGoal.units = new_goal_units

                # Update the line item in GAM
                updated_line_items = line_item_service.updateLineItems([line_item])

                if updated_line_items:
                    logger.info(
                        f"✓ Updated line item {line_item_id} budget: ${new_budget} {currency} "
                        f"(goal units: {new_goal_units}, pricing: {pricing_model})"
                    )
                    return True
                else:
                    logger.error(f"Failed to update line item {line_item_id} - GAM API returned no results")
                    return False

            except Exception as e:
                error_str = str(e)
                # Check if this is a NO_FORECAST_YET error
                if "NO_FORECAST_YET" in error_str and attempt < max_retries - 1:
                    # Wait with exponential backoff (capped at 30s)
                    # Sequence: 5s, 10s, 20s, 30s, 30s (total ~95s for 5 retries)
                    wait_time = min(5 * (2**attempt), 30)
                    logger.warning(
                        f"⏳ Line item {line_item_id} forecasting not ready yet - retrying in {wait_time}s "
                        f"(attempt {attempt + 1}/{max_retries})"
                    )
                    time.sleep(wait_time)
                    continue  # Retry
                else:
                    # Non-retryable error or last attempt
                    logger.error(f"Error updating line item {line_item_id} budget: {e}")
                    return False

        # All retries exhausted
        logger.error(f"Failed to update line item {line_item_id} budget after {max_retries} attempts")
        return False

    def pause_line_item(self, line_item_id: str) -> bool:
        """Pause a line item in GAM with the ``PauseLineItems`` action.

        Returns:
            True if the line item is paused afterwards, False otherwise
        """
        return self._perform_line_item_action(
            line_item_id, "PauseLineItems", applied_when=lambda status: status in _PAUSED_STATUSES
        )

    def pause_line_items_created_paused(self, line_item_ids: Iterable[str]) -> list[str]:
        """Pause the line items of packages the buyer created paused; return the ids GAM did not pause.

        Call it after the order is approved. On a line item of a draft order GAM refuses
        ``PauseLineItems`` with ``LineItemOperationError.NOT_APPLICABLE`` (observed
        2026-12-03), and a ``status`` sent with ``createLineItems`` is ignored, so approval
        is the first moment a pause can be applied. Safe to repeat: a line item that is
        already paused counts as paused.
        """
        not_paused = []
        for line_item_id in line_item_ids:
            try:
                paused = self.pause_line_item(line_item_id)
            except AdCPGoneError:
                # Approval may still be racing another path. Preserve this job's
                # failed-ID contract so its bounded retry and archive still run.
                paused = False
            if not paused:
                not_paused.append(line_item_id)
        return not_paused

    def pause_created_paused_or_archive(self, order_id: str, line_item_ids: Iterable[str]) -> str | None:
        """Pause the line items of packages created paused in an approved order; return why it failed, or None.

        media-buy/package-request.json: "Paused packages do not deliver impressions". Every
        path that approves an order calls this right after its approval, because GAM takes
        the pause only then.

        A line item GAM did not pause is tried a second time: one path may run next to
        another that approves the same order, and one transient GAM error must not undo a
        buy the other has completed. When a line item is still not paused, the order is
        archived, because the caller is about to report a failure and nothing may stay live
        in GAM behind it. The returned text names the line items and says whether the
        archive worked.
        """
        not_paused = self.pause_line_items_created_paused(line_item_ids)
        if not_paused:
            not_paused = self.pause_line_items_created_paused(not_paused)
        if not not_paused:
            return None
        try:
            archived = self.archive_order(order_id)
        except Exception as exception:
            logger.error(f"Archiving order {order_id} after a failed pause raised: {exception}")
            archived = False
        return (
            f"Order {order_id} was approved, but GAM did not pause line items {not_paused}; order archived: {archived}"
        )

    def resume_line_item(self, line_item_id: str) -> bool:
        """Resume a line item in GAM with the ``ResumeLineItems`` action.

        Returns:
            True if the line item runs afterwards (``_RUNNING_STATUSES``), False otherwise
        """
        return self._perform_line_item_action(
            line_item_id, "ResumeLineItems", applied_when=lambda status: status in _RUNNING_STATUSES
        )

    def _perform_line_item_action(self, line_item_id: str, action: str, *, applied_when: Callable[[str], bool]) -> bool:
        """Perform one GAM line item action and say whether the line item ended in the wanted state.

        ``LineItem.status`` is read-only in GAM ("This attribute is readonly"), so a pause or a
        resume is an action on ``performLineItemAction`` and never a write through
        ``updateLineItems``: GAM accepts such a write and leaves the status as it was.

        ``numChanges: 0`` does not say whether the line item is in the wanted state: a line
        item that was already there changes nothing either. ``applied_when`` reads the status
        GAM holds afterwards, so an action that changed nothing is a success only when the
        line item is already in the wanted state. An action GAM refuses raises instead
        (observed: ``ResumeLineItems`` on a line item with no active creative raises
        ``HAS_NO_ACTIVE_CREATIVES``). Known state refusals raise INVALID_STATE;
        other failures keep the existing False contract for transient updates.
        """
        try:
            line_item_service = self.client_manager.get_service("LineItemService")

            statement_builder = ad_manager.StatementBuilder()
            statement_builder.Where("id = :lineItemId")
            statement_builder.WithBindVariable("lineItemId", int(line_item_id))
            statement = statement_builder.ToStatement()

            if self._update_rollback is not None:
                prior = self._action_status(line_item_service, statement)
                if prior is not None and not applied_when(prior):
                    # A lost response is not proof of no mutation. Reconcile this
                    # attempted write too, using actual before/after vendor state.
                    self._update_rollback.callback(
                        self._restore_action, line_item_service, statement, line_item_id, prior, applied_when
                    )
            return self._apply_action(line_item_service, statement, action, applied_when)

        except Exception as e:
            logger.error(f"{action} failed for line item {line_item_id}: {e}")
            classified = map_gam_exception(e)
            if isinstance(classified, AdCPGoneError):
                raise classified from e
            return False

    @staticmethod
    def _action_status(line_item_service: ZeepServiceProxy, statement: dict[str, Any]) -> str | None:
        current = line_item_service.getLineItemsByStatement(statement)
        line_items = current["results"] if current and "results" in current else []
        return str(line_items[0]["status"]) if line_items else None

    def _apply_action(
        self,
        line_item_service: ZeepServiceProxy,
        statement: dict[str, Any],
        action: str,
        applied_when: Callable[[str], bool],
    ) -> bool:
        """The one SOAP writer, shared by normal actions and restoration."""
        result = line_item_service.performLineItemAction({"xsi_type": action}, statement)
        if result and "numChanges" in result and result["numChanges"] > 0:
            return True
        status = self._action_status(line_item_service, statement)
        return status is not None and applied_when(status)

    def _restore_action(
        self,
        line_item_service: ZeepServiceProxy,
        statement: dict[str, Any],
        line_item_id: str,
        prior: str,
        written_when: Callable[[str], bool],
    ) -> None:
        """Restore pause intent; preserve intervening unrelated vendor state."""
        prior_states = _PAUSED_STATUSES if prior in _PAUSED_STATUSES else _RUNNING_STATUSES
        current = self._action_status(line_item_service, statement)
        if current == prior or (prior in prior_states and current in prior_states):
            return
        evidence = f"line item {line_item_id}: prior={prior}, current={current}"
        if prior not in prior_states or current is None or not written_when(current):
            raise RuntimeError(f"GAM action restoration cannot overwrite changed state; {evidence}")
        inverse = "PauseLineItems" if prior in _PAUSED_STATUSES else "ResumeLineItems"
        write_error: Exception | None = None
        try:
            self._apply_action(line_item_service, statement, inverse, prior_states.__contains__)
        except Exception as error:
            write_error = error
        try:
            restored = self._action_status(line_item_service, statement)
        except Exception as read_error:
            if write_error is not None:
                raise ExceptionGroup(evidence, [write_error, read_error]) from None
            raise
        if restored in prior_states:
            return
        raise RuntimeError(f"GAM action restoration failed; {evidence}, restored={restored}") from write_error

    def get_advertisers(
        self, search_query: str | None = None, limit: int = 500, fetch_all: bool = False
    ) -> list[dict[str, Any]]:
        """Get list of advertisers (companies) from GAM for advertiser selection.

        Args:
            search_query: Optional search string to filter by name (uses LIKE '%query%')
            limit: Maximum number of results per page (default: 500, max: 500)
            fetch_all: If True, fetches ALL advertisers with pagination (can be slow for large networks)

        Returns:
            List of advertisers with id, name, and type for dropdown selection

        Performance Notes:
            - For networks with 1000+ advertisers, use search_query to filter results
            - fetch_all=True can take 5-10 seconds for networks with thousands of advertisers
            - Default behavior (limit=500, no search) is fast but may not return all advertisers
        """
        logger.info(f"Loading GAM advertisers (search={search_query}, limit={limit}, fetch_all={fetch_all})")

        try:
            company_service = self.client_manager.get_service("CompanyService")
            statement_builder = ad_manager.StatementBuilder()

            # Sanitize and validate search query
            if search_query:
                # Strip whitespace and limit length to prevent abuse
                search_query = search_query.strip()[:100]
                if not search_query:
                    # If query is empty after stripping, treat as no search
                    search_query = None

            # Build WHERE clause
            if search_query:
                # Use LIKE filter for name search (case-insensitive wildcard matching)
                # Note: WithBindVariable() properly escapes the search string, preventing SQL injection
                statement_builder.Where("type = :type AND name LIKE :search")
                statement_builder.WithBindVariable("type", "ADVERTISER")
                statement_builder.WithBindVariable("search", f"%{search_query}%")
                logger.info(f"Filtering advertisers by name LIKE '%{search_query}%'")
            else:
                statement_builder.Where("type = :type")
                statement_builder.WithBindVariable("type", "ADVERTISER")

            # Enforce max limit per page
            limit = min(limit, 500)

            advertisers = []
            total_result_set_size = 0

            if fetch_all:
                # Fetch ALL advertisers with pagination (can be slow for large networks)
                logger.info("Fetching all advertisers with pagination...")
                while True:
                    result = company_service.getCompaniesByStatement(statement_builder.ToStatement())

                    if result and hasattr(result, "results"):
                        total_result_set_size = int(getattr(result, "totalResultSetSize", 0))
                        logger.info(
                            f"Fetched {len(result.results)} advertisers "
                            f"(offset: {statement_builder.offset}, total: {total_result_set_size})"
                        )

                        for company in result.results:
                            advertisers.append(
                                {
                                    "id": str(company.id),
                                    "name": company.name,
                                    "type": company.type,
                                }
                            )

                        statement_builder.offset += len(result.results)

                        # Check if we've fetched all results
                        if statement_builder.offset >= total_result_set_size:
                            break
                    else:
                        logger.info("No advertisers found")
                        break
            else:
                # Fetch first page only (fast, but may not return all advertisers)
                statement_builder.Limit(limit)
                result = company_service.getCompaniesByStatement(statement_builder.ToStatement())

                if result and hasattr(result, "results"):
                    total_result_set_size = int(getattr(result, "totalResultSetSize", 0))
                    logger.info(
                        f"Fetched {len(result.results)} of {total_result_set_size} total advertisers (limited to {limit})"
                    )

                    for company in result.results:
                        advertisers.append(
                            {
                                "id": str(company.id),
                                "name": company.name,
                                "type": company.type,
                            }
                        )

            logger.info(f"✓ Loaded {len(advertisers)} advertisers from GAM")
            return sorted(advertisers, key=lambda x: x["name"])

        except Exception as e:
            logger.error(f"Error loading advertisers: {str(e)}")
            return []
