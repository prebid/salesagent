"""
Google Ad Manager (GAM) Adapter - Refactored Version

This is the refactored Google Ad Manager adapter that uses a modular architecture.
The main adapter class acts as an orchestrator, delegating specific operations
to specialized manager classes.
"""

# Export constants for backward compatibility
__all__ = [
    "GUARANTEED_LINE_ITEM_TYPES",
    "NON_GUARANTEED_LINE_ITEM_TYPES",
]

import logging
from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Any

from src.adapters.base import AdapterCapabilities, AdServerAdapter, TargetingCapabilities
from src.adapters.gam import buy_execution, buy_plan, creative_execution, reporting, update_execution
from src.adapters.gam.client import GAMClientManager
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.gam.managers import (
    GAMInventoryManager,
    GAMOrdersManager,
    GAMSyncManager,
    GAMTargetingManager,
)
from src.adapters.gam.managers.orders import GUARANTEED_LINE_ITEM_TYPES, NON_GUARANTEED_LINE_ITEM_TYPES
from src.adapters.gam.utils.error_handler import GAM_CALL_ERRORS, map_gam_exception, translate_gam_faults
from src.adapters.gam_implementation_config_schema import CustomTargeting, GAMProductConfig
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CatalogEntry,
    CreativePlan,
    DeliveryReport,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.audit_logger import AuditLogger
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas import ReportingPeriod
from src.services.ai.config import SellerAIConfig

logger = logging.getLogger(__name__)


class GoogleAdManager(AdServerAdapter[GAMProductConfig]):
    """Google Ad Manager adapter using modular architecture."""

    adapter_name = "google_ad_manager"
    _rfc_connection: GAMConnectionConfig
    connection_config_class = GAMConnectionConfig
    product_config_class = GAMProductConfig

    def sync_catalog(self) -> Iterator[CatalogEntry]:
        for unit in self.inventory_manager.discover_ad_units():
            yield CatalogEntry(
                kind="ad_unit",
                object_id=str(unit.id),
                name=unit.name,
                parent_id=str(unit.parent_id) if unit.parent_id is not None else None,
            )
        for placement in self.inventory_manager.discover_placements():
            yield CatalogEntry(kind="placement", object_id=str(placement.id), name=placement.name)

    @translate_gam_faults
    def plan(self, buy: BuyToPlace[GAMProductConfig]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        if buy.advertiser_id != self.advertiser_id:
            raise AdCPConfigurationError(field="advertiser_id")
        return buy_plan.plan_gam_buy(buy, self._rfc_connection, self.targeting_manager)

    @translate_gam_faults
    def execute(self, plan: Plan) -> Placement:
        from datetime import UTC

        if not isinstance(plan, buy_plan.GAMBuyPlan):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.connection_id)
        if plan.network_code != self.network_code or plan.advertiser_id != self.advertiser_id:
            raise AdCPConfigurationError(field="plan")
        return buy_execution.execute_gam_buy(
            plan,
            self.client_manager,
            now=datetime.now(UTC),
            resolve_value=self.targeting_manager._get_or_create_custom_targeting_value,
            tenant_ai_config=self._tenant_ai_config,
        )

    @translate_gam_faults
    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        zone = self._rfc_connection.network_time_zone
        if zone is None:
            raise AdCPConfigurationError(field="network_time_zone")
        return update_execution.plan_update(placed, changes, zone)

    @translate_gam_faults
    def execute_update(self, plan: UpdatePlan) -> Placement:
        if not isinstance(plan, update_execution.GAMUpdatePlan):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.placed.connection_id)
        return update_execution.execute_update(plan, self.client_manager)

    @translate_gam_faults
    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return creative_execution.plan_creatives(placed, assignments, self.client_manager)

    @translate_gam_faults
    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        if not isinstance(plan, creative_execution.GAMResolvedCreativePlan):
            raise AdCPConfigurationError(field="plan")
        self._require_connection(plan.connection_id)
        return creative_execution.execute_creatives(plan, self.client_manager)

    @translate_gam_faults
    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        self._require_connection(placed.connection_id)
        return reporting.report(placed, period, self.client_manager)

    @translate_gam_faults
    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        for placement in placed:
            self._require_connection(placement.connection_id)
        return reporting.snapshot(placed, self.client_manager)

    capabilities = AdapterCapabilities(
        supports_realtime_reporting=True,  # Snapshots via cached GAM line item stats
        supports_creative_trafficking=True,
        uploads_html5_bundles=True,  # Html5Creative.html5Asset.assetByteArray
    )

    # GAM supports display, olv (online video), and social advertising
    # V3 channel names: video → olv, native → social
    default_channels = ["display", "olv", "social"]

    # GAM provides its own delivery measurement via Google Ad Manager reporting
    default_delivery_measurement = {
        "provider": "google_ad_manager",
        "notes": "Delivery measured by Google Ad Manager ad serving and reporting",
    }

    def __init__(
        self,
        config: dict[str, Any],
        principal,
        *,
        network_code: str,
        advertiser_id: str | None = None,
        trafficker_id: str | None = None,
        audit_logger: AuditLogger | None = None,
        tenant_id: str | None = None,
        targeting_config: dict[str, Any] | None = None,
        naming_templates: tuple[str | None, str | None] | None = None,
        tenant_ai_config: SellerAIConfig,
    ):
        """Initialize Google Ad Manager adapter with modular managers.

        Args:
            config: Configuration dictionary
            principal: Principal object for authentication
            network_code: GAM network code
            advertiser_id: GAM advertiser ID (optional, required only for order/campaign operations)
            trafficker_id: GAM trafficker ID (optional, required only for order/campaign operations)
            audit_logger: Audit logging instance
            tenant_id: Tenant identifier
            targeting_config: Pre-loaded targeting config from AdapterConfigRepository.
                If None, uses empty defaults (caller should pre-load via repository).
            naming_templates: Pre-loaded (order_template, line_item_template) tuple.
                If None, uses (None, None) defaults.
            tenant_ai_config: What AI the seller configured (``TenantContext.ai_config``),
                for the order name's ``{auto_name}``. Required: ``None`` means the seller
                configured nothing, so it is stated, never defaulted.
        """
        super().__init__(config, principal, None, tenant_id)
        assert self.tenant_id is not None  # Guaranteed by base class validation

        self.network_code = network_code
        self.advertiser_id = advertiser_id
        self.trafficker_id = trafficker_id
        self.refresh_token = config.get("refresh_token")
        self.key_file = config.get("service_account_key_file")
        self.service_account_json = config.get("service_account_json")
        self.principal = principal

        # Validate configuration
        self.network_code = self._require_config(self.network_code, field="network_code")

        # Validate advertiser_id is numeric if provided (GAM expects integer company IDs)
        if advertiser_id is not None and advertiser_id != "":
            # Format check (distinct from the _require_config presence guards above):
            # advertiser_id is optional, but if provided it must parse as an integer.
            try:
                int(advertiser_id)
            except (ValueError, TypeError) as e:
                raise AdCPConfigurationError(
                    details=ConfigurationDetails(rejected_value=str(advertiser_id)),
                    field="advertiser_id",
                ) from e

        # advertiser_id is only required for order/campaign operations, not inventory sync

        # Use pre-loaded config from caller (no DB query in __init__)
        self._targeting_config = targeting_config
        self._order_name_template: str | None = naming_templates[0] if naming_templates else None
        self._line_item_name_template: str | None = naming_templates[1] if naming_templates else None
        self._tenant_ai_config = tenant_ai_config
        self._placement_targeting_map: dict[str, str] = {}

        if not self.key_file and not self.service_account_json and not self.refresh_token:
            raise AdCPConfigurationError(
                field="authentication",
            )

        # Initialize modular components
        self.client_manager = GAMClientManager(self.config, self.network_code)
        # Legacy client property for backward compatibility
        self.client = self.client_manager.get_client()

        # Initialize manager components with pre-loaded config
        self.targeting_manager = GAMTargetingManager(
            self.tenant_id, gam_client=self.client, targeting_config=self._targeting_config
        )

        # Initialize orders manager (advertiser_id/trafficker_id optional for query operations)
        self.orders_manager = GAMOrdersManager(self.client_manager)

        # Inventory manager doesn't need advertiser_id
        self.inventory_manager = GAMInventoryManager(self.client_manager, self.tenant_id)

        # Sync manager only needs inventory manager for inventory sync
        self.sync_manager = GAMSyncManager(
            self.client_manager, self.inventory_manager, self.orders_manager, self.tenant_id
        )

    def _ensure_trafficker_id(self) -> None:
        """Take the GAM user the adapter signs in as for trafficker_id, when the tenant configured none.

        Asked when an order operation first needs it, not in ``__init__``: the adapter is also
        built for inventory sync and queries, which need no trafficker. A refused lookup raises
        the fault's own classification (a quota fault is RATE_LIMITED), never a missing-config
        error.
        """
        if self.trafficker_id:
            return
        try:
            current_user = self.client.GetService("UserService").getCurrentUser()
        except GAM_CALL_ERRORS as fault:
            raise map_gam_exception(fault) from fault
        # A zeep User reads by item; it has no ``.get``.
        self.trafficker_id = str(current_user["id"])
        logger.info(f"Auto-detected trafficker_id: {self.trafficker_id} ({current_user['name']})")

    # Legacy methods for backward compatibility - delegated to managers
    def _init_client(self):
        """Initializes the Ad Manager client (legacy - now handled by client manager)."""
        if self.client_manager:
            return self.client_manager.get_client()
        return None

    def _get_oauth_credentials(self):
        """Get OAuth credentials (legacy - now handled by auth manager)."""
        if self.client_manager:
            return self.client_manager.auth_manager.get_credentials()
        return None

    # Legacy targeting methods - delegated to targeting manager
    def _validate_targeting(self, targeting_overlay):
        """Validate targeting and return unsupported features (delegated to targeting manager)."""
        return self.targeting_manager.validate_targeting(targeting_overlay)

    def _build_targeting(self, targeting_overlay, product_custom_targeting: CustomTargeting | None = None):
        """Build GAM targeting criteria from AdCP targeting (delegated to targeting manager)."""
        return self.targeting_manager.build_targeting(targeting_overlay, product_custom_targeting)

    # HITL (Human-in-the-Loop) support methods

    # Legacy admin/business logic methods for backward compatibility

    def _require_orders_manager(self) -> GAMOrdersManager:
        """Return the orders manager, or raise if the adapter is not configured for it."""
        manager = self.orders_manager
        if not manager:
            raise AdCPConfigurationError(field="orders_manager")
        return manager

    def _check_order_has_guaranteed_items(self, order_id):
        """Check if order has guaranteed line items (delegated to orders manager)."""
        return self._require_orders_manager().check_order_has_guaranteed_items(order_id)

    @staticmethod
    def get_supported_pricing_models() -> set[str]:
        """Return set of pricing models GAM adapter supports.

        Google Ad Manager supports:
        - CPM: All line item types
        - VCPM: STANDARD only (viewable CPM)
        - CPC: STANDARD, SPONSORSHIP, NETWORK, PRICE_PRIORITY
        - FLAT_RATE: SPONSORSHIP (translated to CPD internally)

        Returns:
            Set of pricing model strings supported by this adapter
        """
        return {"cpm", "vcpm", "cpc", "flat_rate"}

    @staticmethod
    def get_targeting_capabilities() -> TargetingCapabilities:
        """Return targeting capabilities GAM adapter supports.

        Declares the geo targeting this adapter books: countries, regions and Nielsen
        DMAs, for the codes in its geo data (src/adapters/gam/geo_codes.json); any other
        code is refused. Postal codes are refused, so no postal system is declared.

        Returns:
            TargetingCapabilities describing GAM's targeting support
        """
        return TargetingCapabilities(
            geo_countries=True,
            geo_regions=True,
            nielsen_dma=True,
        )

    # Legacy properties for backward compatibility
    @property
    def GEO_COUNTRY_MAP(self):
        return self.targeting_manager.geo_country_map

    @property
    def GEO_REGION_MAP(self):
        return self.targeting_manager.geo_region_map

    @property
    def GEO_METRO_MAP(self):
        return self.targeting_manager.geo_metro_map

    @property
    def DEVICE_TYPE_MAP(self):
        return self.targeting_manager.DEVICE_TYPE_MAP

    @property
    def SUPPORTED_MEDIA_TYPES(self):
        return self.targeting_manager.SUPPORTED_MEDIA_TYPES

    def archive_order(self, order_id: str) -> bool:
        """Archive a GAM order for cleanup purposes (delegated to orders manager)."""
        self._ensure_trafficker_id()
        if not self.advertiser_id or not self.trafficker_id:
            self.log(
                "[red]Error: GAM adapter not configured for order operations (missing advertiser_id or trafficker_id)[/red]"
            )
            return False
        return self.orders_manager.archive_order(order_id)

    def get_advertisers(
        self, search_query: str | None = None, limit: int = 500, fetch_all: bool = False
    ) -> list[dict[str, Any]]:
        """Get list of advertisers from GAM (delegated to orders manager).

        Args:
            search_query: Optional search string to filter by name (uses LIKE '%query%')
            limit: Maximum number of results per page (default: 500, max: 500)
            fetch_all: If True, fetches ALL advertisers with pagination (can be slow for large networks)

        Returns:
            List of advertisers with id, name, and type
        """
        return self.orders_manager.get_advertisers(search_query=search_query, limit=limit, fetch_all=fetch_all)

    def _create_order_statement(self, order_id: int):
        """Helper method to create a GAM statement for order filtering."""
        return self.orders_manager.create_order_statement(order_id)

    # Inventory management methods - delegated to inventory manager
    def discover_ad_units(self, parent_id=None, max_depth=10):
        """Discover ad units in the GAM network (delegated to inventory manager)."""
        return self.inventory_manager.discover_ad_units(parent_id, max_depth)

    def discover_placements(self):
        """Discover all placements in the GAM network (delegated to inventory manager)."""
        return self.inventory_manager.discover_placements()

    def discover_custom_targeting(self):
        """Discover all custom targeting keys and values (delegated to inventory manager)."""
        return self.inventory_manager.discover_custom_targeting()

    def discover_audience_segments(self):
        """Discover audience segments (delegated to inventory manager)."""
        return self.inventory_manager.discover_audience_segments()

    def sync_all_inventory(self):
        """Perform full inventory sync (delegated to inventory manager)."""
        return self.inventory_manager.sync_all_inventory()

    def build_ad_unit_tree(self):
        """Build hierarchical ad unit tree (delegated to inventory manager)."""
        return self.inventory_manager.build_ad_unit_tree()

    def get_targetable_ad_units(self, include_inactive=False, min_sizes=None):
        """Get targetable ad units (delegated to inventory manager)."""
        return self.inventory_manager.get_targetable_ad_units(include_inactive, min_sizes)

    def suggest_ad_units_for_product(self, creative_sizes, keywords=None):
        """Suggest ad units for product (delegated to inventory manager)."""
        return self.inventory_manager.suggest_ad_units_for_product(creative_sizes, keywords)

    def validate_inventory_access(self, ad_unit_ids):
        """Validate inventory access (delegated to inventory manager)."""
        return self.inventory_manager.validate_inventory_access(ad_unit_ids)

    # Sync management methods - delegated to sync manager
    def sync_inventory(self, force=False, custom_targeting_limit=1000):
        """Synchronize inventory data from GAM (delegated to sync manager)."""
        return self.sync_manager.sync_inventory(force, custom_targeting_limit)

    def sync_orders(self, force=False):
        """Synchronize orders data from GAM (delegated to sync manager)."""
        return self.sync_manager.sync_orders(force)

    def sync_full(self, force=False, custom_targeting_limit=1000):
        """Perform full synchronization (delegated to sync manager)."""
        return self.sync_manager.sync_full(force, custom_targeting_limit)

    def sync_selective(self, sync_types, custom_targeting_limit=1000, audience_segment_limit=None):
        """Perform selective synchronization (delegated to sync manager)."""
        return self.sync_manager.sync_selective(sync_types, custom_targeting_limit, audience_segment_limit)

    def get_sync_status(self, db_session, sync_id):
        """Get sync status (delegated to sync manager)."""
        return self.sync_manager.get_sync_status(db_session, sync_id)

    def get_sync_history(self, db_session, limit=10, offset=0, status_filter=None):
        """Get sync history (delegated to sync manager)."""
        return self.sync_manager.get_sync_history(db_session, limit, offset, status_filter)

    def needs_sync(self, db_session, sync_type, max_age_hours=24):
        """Check if sync is needed (delegated to sync manager)."""
        return self.sync_manager.needs_sync(db_session, sync_type, max_age_hours)
