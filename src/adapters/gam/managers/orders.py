"""
GAM Orders Manager

Handles status checks, management, and lifecycle operations
for Google Ad Manager orders.
"""

import copy
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NotRequired, Required, TypedDict

from googleads import ad_manager

from src.adapters.gam.creative_plan import placed_sizes, placeholder_sizes
from src.adapters.gam.utils.timeout_handler import timeout
from src.core.errors.details import CapabilityRefusalDetails
from src.core.exceptions import (
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
)
from src.core.traffic_carrier import CreativeToTraffic

logger = logging.getLogger(__name__)

# Line item type constants for GAM automation
GUARANTEED_LINE_ITEM_TYPES = {"STANDARD", "SPONSORSHIP"}
NON_GUARANTEED_LINE_ITEM_TYPES = {"NETWORK", "BULK", "PRICE_PRIORITY", "HOUSE"}


class GamCreativePlaceholder(TypedDict):
    """One GAM ``CreativePlaceholder`` as this seller sends it (Ad Manager API v202602).

    A dict, because Google's SOAP client takes one.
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


def _format_template_placeholder(platform_config: object) -> GamCreativePlaceholder | None:
    """A format's own GAM template has a 1x1 native slot, independent of the product default."""
    template = platform_config
    for key in ("gam", "creative_placeholder", "creative_template_id"):
        if template is None:
            return None
        if not isinstance(template, Mapping):
            raise AdCPConfigurationError(field="format_overrides")
        template = template.get(key)
    if template is None:
        return None
    if not isinstance(template, (int, str)):
        raise AdCPConfigurationError(field="creative_template_id")
    return {
        "expectedCreativeCount": 1,
        "size": {"width": 1, "height": 1, "isAspectRatio": False},
        "creativeSizeType": "NATIVE",
        "creativeTemplateId": _gam_id(template, "creative_template_id"),
    }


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


class GAMFrequencyCap(TypedDict):
    maxImpressions: int
    numTimeUnits: int
    timeUnit: str


class GAMVideoSettings(TypedDict, total=False):
    companionDeliveryOption: str
    videoMaxDuration: int


class GAMProductSettings(GAMVideoSettings, total=False):
    creativeRotationType: Required[str]
    environmentType: Required[str]
    frequencyCaps: list[GAMFrequencyCap]
    appliedLabels: list[dict[str, int | str]]
    discount: float
    discountType: str
    allowOverbook: bool
    skipInventoryCheck: bool
    disableViewabilityAvgRevenueOptimization: bool
    creativeTargetings: list[dict[str, Any]]


def refuse_skip_offset(skip_offset: object) -> None:
    """An authored offset has no GAM WSDL field; the seller must repair its template.

    Pinned spec compliance-error-codes.mdx#configuration-error: this is seller-owned,
    not buyer-correctable. Refuse before any write, including a configured zero.
    """
    if skip_offset is not None:
        raise AdCPConfigurationError(field="skip_offset")


def refuse_video_max_duration(environment_type: str, video_max_duration: int | None) -> None:
    """The current GAM WSDL requires an authored positive millisecond maximum for video.

    Pinned compliance-error-codes.mdx#error-code-configuration-error: this is seller-owned
    configuration, refused before any vendor write, not a buyer-correctable duration.
    """
    if environment_type == "VIDEO_PLAYER" and (not video_max_duration or video_max_duration < 0):
        raise AdCPConfigurationError(field="video_max_duration")


def frequency_cap_payload(max_impressions: int, time_range: int, time_unit: str) -> GAMFrequencyCap:
    return {"maxImpressions": max_impressions, "numTimeUnits": time_range, "timeUnit": time_unit}


def _video_product_settings(
    environment_type: str, companion_delivery_option: str | None, video_max_duration: int | None
) -> GAMVideoSettings:
    result: GAMVideoSettings = {}
    if environment_type == "VIDEO_PLAYER":
        if companion_delivery_option is not None:
            result["companionDeliveryOption"] = companion_delivery_option
        if video_max_duration is not None:
            result["videoMaxDuration"] = video_max_duration
    return result


def product_line_item_settings(
    *,
    creative_rotation_type: str,
    environment_type: str,
    frequency_caps: Sequence[GAMFrequencyCap] = (),
    labels: Sequence[int | str] = (),
    discount: float | None = None,
    discount_type: str | None = None,
    companion_delivery_option: str | None = None,
    video_max_duration: int | None = None,
    allow_overbook: bool = False,
    skip_inventory_check: bool = False,
    disable_viewability_avg_revenue_optimization: bool = False,
    creative_targetings: Sequence[tuple[str, Mapping[str, Any]]] = (),
) -> GAMProductSettings:
    """Project the same product settings once, from explicit native/legacy inputs.

    Callers retain their validation and omission policies. Only writable appliedLabels
    carries authored labels. Nested values are copied so materialization never aliases
    approved input targeting.
    """
    result: GAMProductSettings = {
        "creativeRotationType": creative_rotation_type,
        "environmentType": environment_type,
    }
    if frequency_caps:
        result["frequencyCaps"] = copy.deepcopy(list(frequency_caps))
    if labels:
        result["appliedLabels"] = [{"labelId": label} for label in labels]
    if discount_type is not None and discount is not None:
        result["discount"], result["discountType"] = discount, discount_type
    result.update(_video_product_settings(environment_type, companion_delivery_option, video_max_duration))
    if allow_overbook:
        result["allowOverbook"] = True
    if skip_inventory_check:
        result["skipInventoryCheck"] = True
    if disable_viewability_avg_revenue_optimization:
        result["disableViewabilityAvgRevenueOptimization"] = True
    if creative_targetings:
        result["creativeTargetings"] = [
            {"name": name, "targeting": copy.deepcopy(dict(targeting))} for name, targeting in creative_targetings
        ]
    return result


def _gam_id(value: str | int, field: str) -> int:
    """Normalize an owned numeric GAM ID, preserving the field on refusal."""
    text = str(value)
    if not text.isascii() or not text.isdecimal():
        raise AdCPConfigurationError(field=field)
    return int(text)


def inventory_targeting(
    *,
    targeted_ad_unit_ids: Sequence[str | int] = (),
    excluded_ad_unit_ids: Sequence[str | int] = (),
    targeted_placement_ids: Sequence[str | int] = (),
    include_descendants: bool = True,
) -> dict[str, Any]:
    """The v202602 InventoryTargeting shape, shared by native and legacy buys.

    AdUnitTargeting uses string IDs; targetedPlacementIds is an xsd:long array.
    Build owned values so neither path mutates a caller's approved targeting.
    """
    result: dict[str, Any] = {}
    for field, key, values in (
        ("targeted_ad_unit_ids", "targetedAdUnits", targeted_ad_unit_ids),
        ("excluded_ad_unit_ids", "excludedAdUnits", excluded_ad_unit_ids),
    ):
        if values:
            result[key] = [
                {"adUnitId": str(_gam_id(value, field)), "includeDescendants": include_descendants} for value in values
            ]
    if targeted_placement_ids:
        result["targetedPlacementIds"] = [_gam_id(value, "targeted_placement_ids") for value in targeted_placement_ids]
    return result


def request_platform_targeting(environment_type: str) -> dict[str, Any]:
    """Video requires this object; an empty list preserves all request platforms.

    The v202602 RequestPlatformTargeting contract makes it read-only for non-video.
    """
    if environment_type == "VIDEO_PLAYER":
        return {"requestPlatformTargeting": {"targetedRequestPlatforms": []}}
    return {}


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

    def __init__(self, client_manager):
        self.client_manager = client_manager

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
