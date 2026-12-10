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
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import cached_property, partial
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self, cast

from src.adapters.connection_config import ConnectionConfigView, ConnectionReadiness, ManagedConnectionField
from src.adapters.gam.connection_config import GAMConnectionConfig, GAMManagedConnection
from src.core.adapter_types import ConnectionConfig
from src.core.resolved_identity import ResolvedIdentity

if TYPE_CHECKING:
    from src.core.schemas import Snapshot


from src.adapters.base import (
    AdapterCapabilities,
    AdapterCreateRequest,
    AdapterCreateResult,
    AdapterUpdateResult,
    LegacyAdServerAdapter,
    TargetingCapabilities,
)

# Import modular components
from src.adapters.gam.client import GAMClientManager, current_network_time_zone
from src.adapters.gam.creative_plan import plan_or_refuse
from src.adapters.gam.managers import (
    GAMCreativesManager,
    GAMInventoryManager,
    GAMOrdersManager,
    GAMSyncManager,
    GAMTargetingManager,
    GAMWorkflowManager,
)

# Re-export constants for backward compatibility
from src.adapters.gam.managers.orders import (
    GUARANTEED_LINE_ITEM_TYPES,
    NON_GUARANTEED_LINE_ITEM_TYPES,
    read_product_settings,
    refuse_skip_offset,
)
from src.adapters.gam.managers.targeting import refuse_unsupported_targeting
from src.adapters.gam.pricing_compatibility import PricingCompatibility
from src.adapters.gam.utils.error_handler import GAM_CALL_ERRORS, map_gam_exception
from src.adapters.gam_data_freshness import GAMDataFreshnessValidator
from src.adapters.gam_implementation_config_schema import GAM_TEMPLATE_FORMAT_TYPES, CustomTargeting, GAMProductConfig
from src.core.adapter_delivery import CachedLineItemStats, MediaBuyDeliveryInputs
from src.core.adapter_product import LegacyProductInputs
from src.core.adapter_types import Activate, BuyToPlace, Placement, Plan, PlanRefusal
from src.core.audit_logger import AuditLogger
from src.core.errors.codes import AppErrorCode
from src.core.errors.details import (
    AdapterFailureDetails,
    CapabilityRefusalDetails,
    ConfigurationDetails,
    EntityRefDetails,
    ErrorProblem,
    ValidationDetails,
)
from src.core.exceptions import (
    AdCPActivationWorkflowError,
    AdCPAdapterError,
    AdCPAuthorizationError,
    AdCPBulkUpdateError,
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPGamUpdateError,
    AdCPLineItemError,
    AdCPPackageNotFoundError,
    AdCPProductUnavailableError,
    AdCPSalesAgentError,
    AdCPValidationError,
    AdCPWorkflowError,
)
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    AffectedPackage,
    AssetStatus,
    CheckMediaBuyStatusResponse,
    MediaPackage,
    ReportingPeriod,
    Snapshot,
)
from src.core.schemas import Product as CatalogProduct
from src.core.stored_package import StoredPackage, stored_package
from src.core.traffic_carrier import AdapterCreativeAsset, CreativesByPackage
from src.services.ai.config import SellerAIConfig

# Set up logger
logger = logging.getLogger(__name__)


class GoogleAdManager(LegacyAdServerAdapter[GAMProductConfig]):
    """Google Ad Manager adapter using modular architecture."""

    key = "google_ad_manager"
    aliases = ("gam",)
    legacy_review_required_field: ClassVar[str] = "gam_manual_approval_required"
    managed_connection = GAMManagedConnection(
        fields=(
            ManagedConnectionField("gam_network_code", "network_code"),
            ManagedConnectionField("gam_trafficker_id", "trafficker_id"),
            ManagedConnectionField(
                "gam_refresh_token", presence_key="has_refresh_token", presence_column="_gam_refresh_token"
            ),
            ManagedConnectionField(legacy_review_required_field, "manual_approval_required", boolean=True),
        ),
        principal_platform=key,
        management_advertiser="placeholder",
        provisioning_advertiser_template="",
        settings_review=("gam_manual_approval", legacy_review_required_field),
        operator_creation=("gam_network_code", "gam_refresh_token"),
    )
    connection_config_class = GAMConnectionConfig
    adapter_name = "google_ad_manager"
    product_config_class = GAMProductConfig
    legacy_serving_holds = True
    legacy_creative_trackers = True
    legacy_creative_weights = True
    legacy_creative_reuse = True
    legacy_requires_line_items = True

    def _legacy_activate(self, placed: Placement, change: Activate) -> None:
        if not self.orders_manager.approve_order(placed.order_id):
            raise AdCPAdapterError()

    def _legacy_upload_assets(self, placed: Placement, assets: list[AdapterCreativeAsset]) -> list[AssetStatus]:
        # Core already decided approval. The old public method still retains its
        # workflow branch for unmigrated callers; the bridge uses the same manager.
        if self.creatives_manager is None:
            raise AdCPConfigurationError(field="advertiser_id")
        return self.creatives_manager.add_creative_assets(
            placed.order_id,
            assets,
            datetime.now(UTC),
            placement_targeting_map=getattr(self, "_placement_targeting_map", None),
        )

    def _legacy_set_serving(self, platform_creative_id: str, *, serving: bool) -> None:
        if self.creatives_manager is None:
            raise AdCPConfigurationError(field="advertiser_id")
        self.creatives_manager.set_creative_serving(platform_creative_id, serving=serving)

    capabilities = AdapterCapabilities(
        gam_inventory_product_template="add_product_gam.html",
        supported_template_types=GAM_TEMPLATE_FORMAT_TYPES,
        supports_inventory_sync=True,
        requires_inventory_cache=True,
        supports_inventory_profiles=True,
        supports_gam_advertiser_picker=True,
        requires_measurement_provider=False,
        uses_synced_gam_orders=True,
        supports_gam_reporting=True,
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
        config: Mapping[str, Any] | ConnectionConfig,
        principal,
        *,
        network_code: str | None,
        advertiser_id: str | None = None,
        trafficker_id: str | None = None,
        audit_logger: AuditLogger | None = None,
        tenant_id: str | None = None,
        targeting_config: Mapping[str, Any] | None = None,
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
        super().__init__(config, principal, None, tenant_id, advertiser_id=advertiser_id)
        assert self.tenant_id is not None  # Guaranteed by base class validation

        self._network_code = network_code
        self.advertiser_id = self.adapter_principal_id if self.connection_config is not None else advertiser_id
        self.trafficker_id = trafficker_id
        self.refresh_token = self.config.get("refresh_token")
        self.key_file = self.config.get("service_account_key_file")
        self.service_account_json = self.config.get("service_account_json")
        self.principal = principal

        # Validate configuration
        if self.connection_config is None:
            self._require_config(self._network_code, field="network_code")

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

        if self.connection_config is None:
            if not self.key_file and not self.service_account_json and not self.refresh_token:
                raise AdCPConfigurationError(field="authentication")
            # Preserve the old constructor contract until its callers migrate.
            _ = self.client
        self.workflow_manager = GAMWorkflowManager(self.tenant_id, principal, audit_logger, self.log)

    @classmethod
    def from_connection_config(
        cls, config: ConnectionConfig, *, identity: ResolvedIdentity, advertiser_id: str | None = None
    ) -> Self:
        cls._check_connection_config(config)
        assert isinstance(config, GAMConnectionConfig)
        adapter = cls(
            config,
            identity.principal,
            tenant_id=identity.tenant_id,
            network_code=config.network_code,
            trafficker_id=config.trafficker_id,
            advertiser_id=advertiser_id,
            targeting_config=ConnectionConfigView(config),
            naming_templates=(config.order_name_template, config.line_item_name_template),
            tenant_ai_config=identity.tenant.ai_config,
        )

        # Packaged geo data belongs to normal construction, never the pure plan.
        _ = adapter.targeting_manager
        return adapter

    @classmethod
    def connection_readiness(cls, config: ConnectionConfig) -> ConnectionReadiness:
        cls._check_connection_config(config)
        assert isinstance(config, GAMConnectionConfig)
        missing = tuple(
            name
            for name, value in (
                ("network_code", config.network_code),
                ("authentication", getattr(config, config.credential_field)),
            )
            if not value
        )
        return ConnectionReadiness(missing_fields=missing)

    @property
    def network_code(self) -> str:
        return self._require_config(self._network_code, field="network_code")

    @cached_property
    def client_manager(self):
        return GAMClientManager(self.config, self.network_code)

    @cached_property
    def client(self):
        return self.client_manager.get_client()

    @cached_property
    def targeting_manager(self):
        return GAMTargetingManager(
            self.tenant_id, targeting_config=self._targeting_config, client_factory=lambda: self.client
        )

    @cached_property
    def orders_manager(self):
        return GAMOrdersManager(self.client_manager, self.advertiser_id, self.trafficker_id)

    @cached_property
    def creatives_manager(self):
        return GAMCreativesManager(self.client_manager, self.advertiser_id) if self.advertiser_id else None

    @cached_property
    def inventory_manager(self):
        return GAMInventoryManager(self.client_manager, self.tenant_id)

    @cached_property
    def sync_manager(self):
        return GAMSyncManager(self.inventory_manager)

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
        self.trafficker_id = self.orders_manager.trafficker_id = str(current_user["id"])
        logger.info(f"Auto-detected trafficker_id: {self.trafficker_id} ({current_user['name']})")

    def plan(self, buy: BuyToPlace[GAMProductConfig]) -> Plan | PlanRefusal:
        from src.adapters.gam.buy_plan import plan_gam_buy
        from src.core.errors.codes import ErrorCode

        if not isinstance(self.connection_config, GAMConnectionConfig):
            return PlanRefusal(problems=(ErrorProblem(code=ErrorCode.CONFIGURATION_ERROR, field="connection_config"),))
        return plan_gam_buy(buy, self.connection_config, self.targeting_manager)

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
    def _requires_manual_approval(self, operation: str) -> bool:
        """Check if an operation requires manual approval based on configuration.

        Args:
            operation: The operation name (e.g., 'create_media_buy', 'add_creative_assets')

        Returns:
            bool: True if manual approval is required for this operation
        """
        return self.manual_approval_required and operation in self.manual_approval_operations

    # Legacy admin/business logic methods for backward compatibility
    def _is_admin_principal(self) -> bool:
        """Check if the current principal has admin privileges."""
        if not hasattr(self.principal, "platform_mappings"):
            return False

        gam_mappings = self.principal.platform_mappings.get("google_ad_manager", {})
        return bool(gam_mappings.get("gam_admin", False) or gam_mappings.get("is_admin", False))

    def _require_creatives_manager(self) -> GAMCreativesManager:
        """Return the creatives manager, or raise if the adapter is not configured for it."""
        manager = self.creatives_manager
        if not manager:
            raise AdCPConfigurationError(field="creatives_manager")
        return manager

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
        return {
            model
            for model in PricingCompatibility.ADCP_TO_GAM_COST_TYPE
            if PricingCompatibility.get_compatible_line_item_types(model)
        }

    @staticmethod
    def get_targeting_capabilities() -> TargetingCapabilities:
        """Return targeting capabilities GAM adapter supports.

        Declares the geo targeting this adapter books: countries, regions and Nielsen
        DMAs, for the codes in its geo data (src/adapters/gam/geo_codes.json); any other
        code is refused. Postal codes are refused, so no postal system is declared.

        Returns:
            TargetingCapabilities describing GAM's targeting support
        """
        from src.adapters.gam.buy_plan import TARGETING_HANDLERS

        return TargetingCapabilities(
            geo_countries={"geo_countries", "geo_countries_exclude"} <= TARGETING_HANDLERS.keys(),
            geo_regions={"geo_regions", "geo_regions_exclude"} <= TARGETING_HANDLERS.keys(),
            nielsen_dma={"geo_metros", "geo_metros_exclude"} <= TARGETING_HANDLERS.keys(),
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

    def _validate_package_targeting(self, packages: Sequence[MediaPackage]) -> None:
        """Keep preflight on the pure C14 policy, without constructing a manager."""
        for package in packages:
            if package.targeting_overlay:
                refuse_unsupported_targeting(package.targeting_overlay)

    def prepare_booking_products(
        self, products: Sequence[CatalogProduct], save_defaults: Callable[[CatalogProduct], None]
    ) -> None:
        from src.core.helpers import enum_value
        from src.services.gam_product_config_service import GAMProductConfigService

        errors = []
        for product in products:
            if not product.implementation_config:
                product.implementation_config = GAMProductConfigService.generate_default_config(
                    delivery_type=enum_value(product.delivery_type) or "non_guaranteed",
                    formats=product.format_ids,
                    format_options=product.format_options,
                )
                save_defaults(product)
            valid, reason = GAMProductConfigService.validate_config(product.implementation_config)
            if not valid:
                errors.append(
                    f"Product '{product.name}' ({product.product_id}) has invalid GAM configuration: {reason}"
                )
        if errors:
            raise AdCPValidationError(details=ValidationDetails(reasons=errors))

    def validate_media_buy_request(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime | Literal["asap"],
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> list[ErrorProblem]:
        """The base checks, plus each creative GAM has no creative for on its package's line item.

        Interim; RFC #2529 folds it into plan(buy).

        Every package's placeholders are computed here
        (``GAMOrdersManager.line_item_placeholders``, the computation ``create_line_items``
        writes, from the same carriers), whether or not the buy names a creative on it. Each
        creative is planned (``plan_or_refuse``, the call the creatives manager makes at upload)
        against them, so a size or kind refused here is one the upload would refuse after the
        order and line items were written. Every creative refusal is a problem naming its
        creative and package; core raises the error. What the placeholder computation itself
        refuses (a format family the product excludes, audio, a format lookup that fails, a
        product setting GAM cannot take) it raises, and core treats that raise as a refusal
        before booking.

        One precedence holds for every package: a buy the base checks refuse is answered with
        their problems, and nothing more is computed for it. Those problems are the buyer's to
        correct in the request, and the corrected request is checked in full.
        """
        from src.core.database.repositories.uow import ProductUoW

        base_problems = super().validate_media_buy_request(
            request,
            packages,
            start_time,
            end_time,
            package_pricing_info,
            creatives_by_package=creatives_by_package,
        )
        if base_problems:
            return base_problems
        problems: list[ErrorProblem] = []

        # Read and closed before the placeholders are computed: the computation opens a
        # session of its own, which would close one still open here.
        product_ids = [package.product_id for package in packages if package.product_id]
        impl_configs = {}
        if product_ids:
            with ProductUoW(self.tenant_id) as uow:
                assert uow.products is not None
                impl_configs = {
                    product.product_id: dict(product.implementation_config or {})
                    for product in uow.products.list_by_ids(product_ids)
                }
        for package in packages:
            creatives = creatives_by_package.get(package.package_id, ())
            config = impl_configs.get(package.product_id, {}) if package.product_id else {}
            placeholders = GAMOrdersManager.line_item_placeholders(
                package, config, creatives, tenant_id=self.tenant_id, log=self.log
            )
            plans = [plan_or_refuse(creative, placeholders, package.package_id) for creative in creatives]
            problems.extend(plan for plan in plans if isinstance(plan, ErrorProblem))
        return problems

    def create_media_buy(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage | None = None,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> AdapterCreateResult:
        """Create a new media buy (order) in GAM - main orchestration method.

        Args:
            request: Full create media buy request
            packages: Simplified package models
            start_time: Campaign start time
            end_time: Campaign end time
            package_pricing_info: Optional validated pricing info (AdCP PR #88)
                Maps package_id → {pricing_model, rate, currency, is_fixed, bid_price}
            creatives_by_package: The carriers ``validate_media_buy_request`` planned, which
                narrow each line item's placeholders as they did there.

        Returns:
            AdapterCreateResult with GAM order details
        """
        self.log("[bold]GoogleAdManager.create_media_buy[/bold] - Creating GAM order")

        # Validate pricing models - check GAM compatibility
        if package_pricing_info:
            for pkg_id, pricing in package_pricing_info.items():
                pricing_model = pricing["pricing_model"]

                # Check if pricing model is supported by GAM adapter at all
                try:
                    gam_cost_type = PricingCompatibility.get_gam_cost_type(pricing_model)
                except AdCPCapabilityNotSupportedError:
                    error_msg = (
                        f"Google Ad Manager adapter does not support '{pricing_model}' pricing. "
                        f"Supported pricing models: CPM, VCPM, CPC, FLAT_RATE. "
                        f"The requested pricing model ('{pricing_model}') is not available in GAM. "
                        f"Please choose a product with compatible pricing."
                    )
                    self.log(f"[red]Error: {error_msg}[/red]")
                    raise AdCPCapabilityNotSupportedError() from None

                self.log(
                    f"📊 Package {pkg_id} pricing: {pricing_model} → GAM {gam_cost_type} "
                    f"({pricing['currency']}, {'fixed' if pricing['is_fixed'] else 'auction'})"
                )

        # Validate that advertiser_id and trafficker_id are configured
        self._ensure_trafficker_id()
        if not self.advertiser_id or not self.trafficker_id:
            error_msg = "GAM adapter is not fully configured for order creation. Missing required configuration: "
            missing = []
            if not self.advertiser_id:
                missing.append("advertiser_id (company_id)")
            if not self.trafficker_id:
                missing.append("trafficker_id")
            error_msg += ", ".join(missing)

            self.log(f"[red]Error: {error_msg}[/red]")
            raise AdCPConfigurationError(field=", ".join(missing))

        # Get products to access implementation_config

        from src.core.database.database_session import get_db_session
        from src.core.database.models import GAMInventory, Product, ProductInventoryMapping

        products_map = {}
        with get_db_session() as db_session:
            for package in packages:
                from sqlalchemy import select

                # Extract product_id from package (not package_id!)
                # package.package_id is like "pkg_prod_610fbb8b_08dec6ae_1"
                # package.product_id is like "prod_610fbb8b"
                product_id = package.product_id
                logger.info(f"Looking up product for package {package.package_id}: product_id={product_id}")

                stmt = select(Product).filter_by(
                    tenant_id=self.tenant_id,
                    product_id=product_id,
                )
                product = db_session.scalars(stmt).first()
                if product:
                    logger.info(f"Found product: {product.product_id} (name={product.name})")
                    # Start with the product's effective config: its own implementation_config
                    # with its inventory profile's inventory overlaid when one is set. Reading the
                    # raw column dropped the profile's inventory.
                    impl_config = dict(product.effective_implementation_config)
                    logger.info(
                        f"Effective implementation_config (inventory_profile_id={product.inventory_profile_id}): "
                        f"{impl_config}"
                    )

                    # Load inventory mappings from ProductInventoryMapping table
                    inventory_stmt = select(ProductInventoryMapping).filter_by(
                        product_id=product.product_id,
                        tenant_id=self.tenant_id,  # Use product_id string, not integer id
                    )
                    inventory_mappings = db_session.scalars(inventory_stmt).all()
                    logger.info(f"Found {len(inventory_mappings)} inventory mappings for product {product.product_id}")

                    if inventory_mappings:
                        # Get GAM ad unit IDs from the mappings
                        ad_unit_ids = []
                        placement_ids = []
                        for mapping in inventory_mappings:
                            logger.info(
                                f"Processing mapping: type={mapping.inventory_type}, inventory_id={mapping.inventory_id}"
                            )
                            if mapping.inventory_type == "ad_unit":
                                # Load the actual GAM inventory record
                                gam_inv_stmt = select(GAMInventory).filter_by(
                                    inventory_id=mapping.inventory_id,  # Match by inventory_id string
                                    inventory_type="ad_unit",
                                    tenant_id=self.tenant_id,
                                )
                                gam_inv = db_session.scalars(gam_inv_stmt).first()
                                if gam_inv:
                                    logger.info(f"Found GAM ad unit: {gam_inv.inventory_id}")
                                    ad_unit_ids.append(str(gam_inv.inventory_id))
                                else:
                                    logger.warning(f"GAM ad unit not found for inventory_id={mapping.inventory_id}")
                            elif mapping.inventory_type == "placement":
                                # Load the actual GAM placement record
                                gam_inv_stmt = select(GAMInventory).filter_by(
                                    inventory_id=mapping.inventory_id,
                                    inventory_type="placement",
                                    tenant_id=self.tenant_id,
                                )
                                gam_inv = db_session.scalars(gam_inv_stmt).first()
                                if gam_inv:
                                    logger.info(f"Found GAM placement: {gam_inv.inventory_id}")
                                    placement_ids.append(str(gam_inv.inventory_id))
                                else:
                                    logger.warning(f"GAM placement not found for inventory_id={mapping.inventory_id}")

                        # Merge inventory mappings into implementation_config
                        if ad_unit_ids:
                            impl_config["targeted_ad_unit_ids"] = ad_unit_ids
                            logger.info(f"Set targeted_ad_unit_ids: {ad_unit_ids}")
                        if placement_ids:
                            impl_config["targeted_placement_ids"] = placement_ids
                            logger.info(f"Set targeted_placement_ids: {placement_ids}")

                    logger.info(f"Final impl_config for {package.package_id}: {impl_config}")
                    products_map[package.package_id] = {
                        "product_id": product.product_id,
                        "implementation_config": impl_config,
                        "delivery_type": product.delivery_type,
                    }
                else:
                    logger.error(f"Product NOT FOUND for package_id: {package.package_id}")

        # Validate products have required inventory targeting BEFORE creating order
        # This prevents the "hidden failure" where order is created but line items fail
        product_custom_targeting: dict[str, CustomTargeting] = {}
        for package in packages:
            product_config = products_map.get(package.package_id)
            if not product_config:
                error_msg = (
                    f"Product configuration missing for package '{package.package_id}'. "
                    f"Product must exist in database with valid configuration before media buy creation."
                )
                self.log(f"[red]Error: {error_msg}[/red]")
                raise AdCPProductUnavailableError()

            # Cast to dict to satisfy mypy (products_map values are dict[str, Any])
            product_impl_config = cast(dict[str, Any], product_config.get("implementation_config", {}))
            refuse_skip_offset(product_impl_config.get("skip_offset"))
            has_ad_units = product_impl_config.get("targeted_ad_unit_ids")
            has_placements = product_impl_config.get("targeted_placement_ids")

            if not has_ad_units and not has_placements:
                pkg_product_id = product_config.get("product_id", package.package_id)
                error_msg = (
                    f"Product '{pkg_product_id}' (package '{package.package_id}') is not configured with inventory targeting. "
                    f"GAM requires all products to have either ad units or placements configured. "
                    f"\n\n⚠️  SETUP REQUIRED: Please configure this product's inventory before accepting media buy requests."
                    f"\n\nTo fix:"
                    f"\n  1. Go to Admin UI → Products → '{pkg_product_id}'"
                    f"\n  2. Click 'Sync Inventory' to load ad units from GAM"
                    f"\n  3. Assign ad units or placements to this product"
                    f"\n  4. Save changes"
                    f"\n\nAlternatively, for testing you can use Mock adapter instead of GAM (set ad_server='mock' on tenant)."
                )
                self.log(f"[red]Error: {error_msg}[/red]")
                raise AdCPProductUnavailableError()

            # Read here because the line item's targeting is built here. The pre-booking
            # check has already read the same settings for this package
            # (``line_item_placeholders``), so a value GAM cannot take was refused there.
            product_custom_targeting[package.package_id] = read_product_settings(
                product_impl_config, package, self.log
            ).custom_targeting_keys

        # Validate targeting from MediaPackage objects (targeting_overlay is populated from request)
        unsupported_features = [
            feature
            for package in packages
            if package.targeting_overlay
            for feature in self._validate_targeting(package.targeting_overlay) or ()
        ]
        if unsupported_features:
            error_msg = f"Unsupported targeting features: {', '.join(unsupported_features)}"
            self.log(f"[red]Error: {error_msg}[/red]")
            raise AdCPCapabilityNotSupportedError()

        # Check if manual approval is required for media buy creation
        # Skip approval workflow if this media buy was already manually approved
        # (when called from execute_approved_media_buy, we're in "post-approval execution" mode)
        already_approved = request.already_approved
        if self._requires_manual_approval("create_media_buy") and not already_approved:
            self.log("[yellow]Manual approval mode - creating workflow step for human intervention[/yellow]")

            # Generate a media buy ID for tracking
            media_buy_id = f"gam_order_{uuid.uuid4().hex[:8]}"

            # Create manual order workflow step
            step_id = self.workflow_manager.create_manual_order_workflow_step(
                request,
                packages,
                start_time,
                end_time,
                media_buy_id,
                order_name_template=self._order_name_template,
                tenant_ai_config=self._tenant_ai_config,
            )

            if step_id:
                return self._build_create_success(
                    media_buy_id,
                    packages,
                    creative_deadline_days=None,
                )
            else:
                raise AdCPWorkflowError()

        # Automatic mode - create order directly
        from src.adapters.gam.utils.constants import GAM_NAME_LIMITS
        from src.adapters.gam.utils.naming import truncate_name_with_suffix
        from src.core.utils.naming import render_order_name

        # Get currency from the request's package pricing (validated upstream in media_buy_create.py)
        # All packages in a media buy use the same currency
        order_currency = "USD"  # Default fallback
        if package_pricing_info:
            for pricing in package_pricing_info.values():
                order_currency = pricing.get("currency", "USD")
                break  # All packages have same currency

        # Generate a pre-order media_buy_id for naming (GAM order_id replaces this in the response)
        pre_order_id = f"gam_{uuid.uuid4().hex[:8]}"
        base_order_name = render_order_name(
            self._order_name_template,
            request,
            packages,
            start_time,
            end_time,
            tenant_ai_config=self._tenant_ai_config,
            media_buy_id=pre_order_id,
        )

        # Add unique identifier to prevent duplicate order names
        unique_suffix = f"mb_{pre_order_id}"
        full_order_name = f"{base_order_name} [{unique_suffix}]"

        # Truncate to GAM's 255-character limit while preserving the unique suffix
        order_name = truncate_name_with_suffix(full_order_name, GAM_NAME_LIMITS["max_order_name_length"])

        # Calculate total budget from package budgets (AdCP v2.2.0)
        total_budget_amount = request.total_budget

        # The flight is written in the network's own zone. Asked before the order exists, so a
        # refused lookup leaves nothing behind in GAM.
        flight_time_zone = current_network_time_zone(self.client_manager.get_client())

        # Build targeting for each package (per AdCP spec, targeting is at package level):
        # the buyer's overlay, ANDed with the product's own custom targeting. Built before
        # the order, so targeting GAM refuses leaves no order behind.
        package_targeting = {}
        for package in packages:
            targeting = self._build_targeting(package.targeting_overlay, product_custom_targeting[package.package_id])
            if targeting:
                package_targeting[package.package_id] = targeting

        order_id = self.orders_manager.create_order(
            order_name=order_name,
            total_budget=total_budget_amount,
            currency=order_currency,
        )

        self.log(f"✓ Created GAM Order ID: {order_id}")

        # Build placement_targeting_map from all products' impl_configs (adcp#208)
        # This maps placement_id → targeting_name for creative-level targeting
        self._placement_targeting_map.clear()  # Reset for this order
        for _pid, prod_info in products_map.items():
            if not prod_info or not isinstance(prod_info, dict):
                continue
            prod_impl_config = cast(dict[str, Any], prod_info.get("implementation_config", {}) or {})
            placement_targeting = cast(list[dict[str, Any]], prod_impl_config.get("placement_targeting", []))
            for pt in placement_targeting:
                placement_id = pt.get("placement_id")
                targeting_name = pt.get("targeting_name")
                if placement_id and targeting_name:
                    # Warn if there's a collision from different products
                    if placement_id in self._placement_targeting_map:
                        existing = self._placement_targeting_map[placement_id]
                        if existing != targeting_name:
                            self.log(
                                f"[yellow]Warning: placement_id '{placement_id}' has conflicting "
                                f"targeting_names: '{existing}' vs '{targeting_name}'. Using '{targeting_name}'[/yellow]"
                            )
                    self._placement_targeting_map[placement_id] = targeting_name

        if self._placement_targeting_map:
            self.log(f"Built placement_targeting_map with {len(self._placement_targeting_map)} placements")

        # Create line items for each package
        try:
            line_item_ids = self.orders_manager.create_line_items(
                order_id=order_id,
                packages=packages,
                start_time=start_time,
                end_time=end_time,
                network_time_zone=flight_time_zone,
                products_map=products_map,
                log_func=self.log,
                tenant_id=self.tenant_id,
                order_name=order_name,
                package_pricing_info=package_pricing_info,
                package_targeting=package_targeting,
                line_item_name_template=self._line_item_name_template,
                creatives_by_package=creatives_by_package,
            )
            self.log(f"✓ Created {len(line_item_ids)} line items")

            # NOTE: platform_line_item_id persistence is handled by media_buy_create.py
            # from AdapterCreateResult.platform_line_item_ids.

            # Approve the order now that it has line items
            # GAM requires line items to exist before an order can be APPROVED
            # Try once - if forecasting not ready, start background task
            self.log(f"[cyan]Attempting to approve GAM Order {order_id} (max_retries=1)[/cyan]")
            try:
                approval_success = self.orders_manager.approve_order(order_id, max_retries=1)
                if approval_success:
                    self.log(f"✓ Approved GAM Order {order_id}")
                else:
                    # Approval failed (likely NO_FORECAST_YET) - start background polling
                    self.log(
                        f"[yellow]Order {order_id} forecasting not ready - starting background approval task[/yellow]"
                    )

                    # Get webhook URL from push notification config — a declared field on
                    # AdapterCreateRequest, so the getattr this replaces (which silently
                    # returned None for a typo) is gone.
                    webhook_url = None
                    push_config = request.push_notification_config
                    if push_config:
                        webhook_url = str(push_config.url)

                    # Get principal_id from adapter's principal object
                    principal_id = self.principal.principal_id if hasattr(self.principal, "principal_id") else "unknown"

                    # Start background approval polling task
                    from src.services.order_approval_service import start_order_approval_background

                    try:
                        approval_id = start_order_approval_background(
                            order_id=order_id,
                            media_buy_id=order_id,  # In automatic mode, media_buy_id = order_id
                            tenant_id=self.tenant_id,
                            principal_id=principal_id,
                            webhook_url=webhook_url,
                            max_attempts=12,  # 2 minutes with 10 second intervals
                            poll_interval_seconds=10,
                        )
                        self.log(f"✓ Started background approval polling (job: {approval_id})")
                    except ValueError as e:
                        self.log(f"[red]Failed to start background approval: {e}[/red]")
            except Exception as approval_error:
                # Non-fatal error - order and line items were created successfully
                self.log(f"[yellow]Warning: Could not approve order {order_id}: {approval_error}[/yellow]")

        except AdCPSalesAgentError:
            raise
        except Exception as e:
            error_msg = f"Order created but failed to create line items: {str(e)}"
            self.log(f"[red]Error: {error_msg}[/red]")

            # CRITICAL: Return media_buy_id=None to indicate failure
            # Even though order was created, line items failed, so media buy is not functional
            # Per AdCP spec: errors present → media_buy_id must be None
            raise AdCPLineItemError()

        # Check if activation approval is needed (guaranteed line items require human approval)
        # package_id -> line item id, from the parallel packages / line_item_ids arrays
        platform_line_item_ids = {
            package.package_id: line_item_id for package, line_item_id in zip(packages, line_item_ids, strict=False)
        }
        self.log(f"[DEBUG] Created platform_line_item_ids mapping: {platform_line_item_ids}")

        has_guaranteed, item_types = self._check_order_has_guaranteed_items(order_id)
        if has_guaranteed:
            self.log("[yellow]Order contains guaranteed line items - creating activation workflow step[/yellow]")

            step_id = self.workflow_manager.create_activation_workflow_step(order_id, packages)

            # media_buy_create.py persists platform_line_item_ids onto the MediaPackage rows
            return self._build_create_success(
                order_id,
                packages,
                creative_deadline_days=None,
                platform_line_item_ids=platform_line_item_ids,
            )

        # media_buy_create.py persists platform_line_item_ids onto the MediaPackage rows
        return self._build_create_success(
            order_id,
            packages,
            creative_deadline_days=None,
            platform_line_item_ids=platform_line_item_ids,
        )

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

    def add_creative_assets(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Create and associate creatives with line items (delegated to creatives manager)."""

        # Validate that creatives manager is initialized
        if not self.creatives_manager:
            error_msg = "GAM adapter is not fully configured for creative operations. Missing required configuration: "
            missing = []
            if not self.advertiser_id:
                missing.append("advertiser_id (company_id)")
            if not self.trafficker_id:
                missing.append("trafficker_id")
            error_msg += ", ".join(missing)

            self.log(f"[red]Error: {error_msg}[/red]")
            return [
                AssetStatus(
                    asset_id=asset.get("asset_id", f"failed_{i}"),
                    status="failed",
                    message=error_msg,
                    creative_id=None,
                )
                for i, asset in enumerate(assets)
            ]

        # Check if manual approval is required for creative assets
        if self._requires_manual_approval("add_creative_assets"):
            self.log("[yellow]Manual approval mode - creating workflow step for creative asset approval[/yellow]")

            # Create approval workflow step
            step_id = self.workflow_manager.create_approval_workflow_step(media_buy_id, "creative_assets_approval")

            if step_id:
                # Return asset statuses indicating they are awaiting approval
                asset_statuses: list[AssetStatus] = []
                for asset in assets:
                    asset_statuses.append(
                        AssetStatus(
                            asset_id=asset.get("asset_id", f"pending_{len(asset_statuses)}"),
                            status="submitted",
                            message=f"Creative asset submitted for approval. Workflow step: {step_id}",
                            creative_id=None,
                        )
                    )
                return asset_statuses
            else:
                # Return failed statuses if workflow creation failed
                asset_statuses = []
                for asset in assets:
                    asset_statuses.append(
                        AssetStatus(
                            asset_id=asset.get("asset_id", f"failed_{len(asset_statuses)}"),
                            status="failed",
                            message="Failed to create approval workflow step",
                            creative_id=None,
                        )
                    )
                return asset_statuses

        # Automatic mode - process creatives directly
        # Pass placement_targeting_map for creative-level targeting (adcp#208)
        placement_targeting_map = getattr(self, "_placement_targeting_map", None)
        return self.creatives_manager.add_creative_assets(
            media_buy_id, assets, today, placement_targeting_map=placement_targeting_map
        )

    def associate_creatives(self, line_item_ids: list[str], platform_creative_ids: list[str]) -> list[dict[str, Any]]:
        """Associate already-uploaded creatives with line items.

        Used when buyer provides creative_ids in create_media_buy, indicating
        creatives were already synced and should be associated immediately.

        Args:
            line_item_ids: GAM line item IDs
            platform_creative_ids: GAM creative IDs (already uploaded)

        Returns:
            List of association results with status
        """
        if not self.creatives_manager:
            self.log("[red]Error: Creatives manager not initialized[/red]")
            return [
                {
                    "line_item_id": lid,
                    "creative_id": cid,
                    "status": "failed",
                    "error": "Creatives manager not initialized",
                }
                for lid in line_item_ids
                for cid in platform_creative_ids
            ]

        results = []

        lica_service = self.client_manager.get_service("LineItemCreativeAssociationService")

        for line_item_id in line_item_ids:
            for creative_id in platform_creative_ids:
                association = {
                    "creativeId": int(creative_id),
                    "lineItemId": int(line_item_id),
                }

                try:
                    lica_service.createLineItemCreativeAssociations([association])
                    self.log(f"[green]✓ Associated creative {creative_id} with line item {line_item_id}[/green]")
                    results.append({"line_item_id": line_item_id, "creative_id": creative_id, "status": "success"})
                except Exception as e:
                    error_msg = str(e)
                    self.log(
                        f"[red]✗ Failed to associate creative {creative_id} with line item {line_item_id}: {error_msg}[/red]"
                    )
                    results.append(
                        {
                            "line_item_id": line_item_id,
                            "creative_id": creative_id,
                            "status": "failed",
                            "error": error_msg,
                        }
                    )

        return results

    def check_media_buy_status(self, media_buy_id: str, today: datetime) -> CheckMediaBuyStatusResponse:
        """Check the status of a media buy in GAM."""
        # This would be implemented with appropriate manager delegation
        # For now, returning a basic implementation
        status = self.orders_manager.get_order_status(media_buy_id)

        return CheckMediaBuyStatusResponse(
            media_buy_id=media_buy_id,
            status=status.lower(),  # Would need to be retrieved from database
        )

    def get_media_buy_delivery(
        self,
        media_buy_id: str,
        date_range: ReportingPeriod,
        today: datetime,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        """Get delivery metrics for a media buy from GAM using ReportService.

        Args:
            media_buy_id: The media buy ID (used to look up GAM order/line items)
            date_range: Reporting period with start/end dates
            today: Current date for time-based calculations

        Returns:
            AdapterGetMediaBuyDeliveryResponse with real metrics from GAM
        """
        from src.adapters.gam_reporting_service import GAMReportingService
        from src.core.schemas import AdapterPackageDelivery, DeliveryTotals

        # Input validation
        if not media_buy_id or not isinstance(media_buy_id, str):
            logger.error(f"Invalid media_buy_id: {media_buy_id}")
            return AdapterGetMediaBuyDeliveryResponse(
                media_buy_id=str(media_buy_id) if media_buy_id else "invalid",
                reporting_period=date_range,
                by_package=[],
                totals=DeliveryTotals(
                    impressions=0, spend=0, clicks=None, ctr=None, completed_views=None, completion_rate=None
                ),
                currency="USD",
            )

        # Sanitize input (basic security check)
        if len(media_buy_id) > 255 or not media_buy_id.isprintable():
            logger.error(f"Suspicious media_buy_id format: {media_buy_id}")
            return AdapterGetMediaBuyDeliveryResponse(
                media_buy_id=media_buy_id[:50],  # Truncate for safety
                reporting_period=date_range,
                by_package=[],
                totals=DeliveryTotals(
                    impressions=0, spend=0, clicks=None, ctr=None, completed_views=None, completion_rate=None
                ),
                currency="USD",
            )

        if delivery_inputs is None:
            logger.error(f"Media buy {media_buy_id} not found in caller's delivery inputs")
            return AdapterGetMediaBuyDeliveryResponse(
                media_buy_id=media_buy_id,
                reporting_period=date_range,
                by_package=[],
                totals=DeliveryTotals(
                    impressions=0, spend=0, clicks=0, ctr=0.0, completed_views=None, completion_rate=None
                ),
                currency="USD",
            )
        currency = delivery_inputs.currency

        # Initialize GAM reporting service
        reporting_service = GAMReportingService(self.client)

        # date_range.start/.end are AwareDatetime objects
        start_dt = date_range.start
        end_dt = date_range.end

        # Determine date range type for reporting
        days_diff = (end_dt - start_dt).days
        if days_diff <= 1:
            range_type: str = "today"
        elif days_diff <= 31:
            range_type = "this_month"
        else:
            range_type = "lifetime"

        # Fetch delivery data from GAM
        # Note: We'll aggregate across all line items associated with this media buy
        reporting_data = reporting_service.get_reporting_data(
            date_range=cast("Literal['lifetime', 'this_month', 'today']", range_type),
            advertiser_id=self.advertiser_id,
            requested_timezone="America/New_York",
        )

        # The figures GAM has reported so far are the answer (get_media_buy_delivery.mdx: "zero or
        # partial metrics"). When GAM has not finished the period, say when to expect it complete.
        _, expected_availability = GAMDataFreshnessValidator.should_retry_later(reporting_data, date_range.end)

        # Aggregate totals across all packages
        total_impressions = reporting_data.metrics.get("total_impressions", 0)
        total_clicks = reporting_data.metrics.get("total_clicks", 0)
        total_spend = reporting_data.metrics.get("total_spend", 0.0)
        avg_ctr = reporting_data.metrics.get("average_ctr", 0.0)

        # Build daily breakdown from reporting data
        daily_breakdown = []
        daily_metrics = {}
        for row in reporting_data.data:
            # Extract date from the row (reporting service uses DATE dimension)
            date_str = row.get("date", row.get("DATE", ""))
            if date_str:
                # Normalize to YYYY-MM-DD using dateutil (handles any format)
                if not isinstance(date_str, str):
                    date_str = str(date_str)
                try:
                    from dateutil import parser as dateutil_parser

                    date_str = dateutil_parser.parse(date_str).strftime("%Y-%m-%d")
                except (ValueError, OverflowError) as e:
                    logger.warning("Unparseable date '%s' in reporting row, skipping: %s", date_str, e)
                    continue

                if date_str not in daily_metrics:
                    daily_metrics[date_str] = {
                        "impressions": 0.0,
                        "spend": 0.0,
                    }
                daily_metrics[date_str]["impressions"] += float(row.get("impressions", 0))
                daily_metrics[date_str]["spend"] += float(row.get("spend", 0.0))

        # Convert daily metrics dict to sorted list of DailyBreakdown objects
        for date_str in sorted(daily_metrics.keys()):
            metrics = daily_metrics[date_str]
            daily_breakdown.append(
                {
                    "date": date_str,
                    "impressions": metrics["impressions"],
                    "spend": metrics["spend"],
                }
            )

        # A package's delivery is its line item's. GAM's report covers every line item of
        # the buy, so a line item with no rows has delivered nothing, and is reported at zero.
        line_item_metrics: dict[str, dict[str, Any]] = {}
        for row in reporting_data.data:
            line_item_id = str(row.get("line_item_id") or "")
            if line_item_id:
                metrics = line_item_metrics.setdefault(line_item_id, {"impressions": 0, "spend": 0.0})
                metrics["impressions"] += row.get("impressions", 0)
                metrics["spend"] += row.get("spend", 0.0)
        # A package can own several vendor line items. Keep every mapping and
        # aggregate their reported figures into the one package result.
        package_metrics: dict[str, dict[str, float]] = {}
        for package_id, line_item_id in delivery_inputs.package_line_item_ids:
            metrics = package_metrics.setdefault(package_id, {"impressions": 0, "spend": 0.0})
            reported = line_item_metrics.get(line_item_id, {})
            metrics["impressions"] += reported.get("impressions", 0)
            metrics["spend"] += reported.get("spend", 0.0)
        by_package = [
            AdapterPackageDelivery(
                package_id=package_id, impressions=int(metrics["impressions"]), spend=metrics["spend"]
            )
            for package_id, metrics in package_metrics.items()
        ]

        return AdapterGetMediaBuyDeliveryResponse(
            media_buy_id=media_buy_id,
            reporting_period=date_range,
            by_package=by_package,
            totals=DeliveryTotals(
                impressions=total_impressions,
                spend=total_spend,
                clicks=total_clicks if total_clicks > 0 else None,
                ctr=avg_ctr if avg_ctr > 0 else None,
                completed_views=None,
                completion_rate=None,
            ),
            currency=currency,
            daily_breakdown=daily_breakdown if daily_breakdown else None,
            expected_availability=expected_availability,
        )

    def get_packages_snapshot(
        self,
        package_refs: list[tuple[str, str, str | None]],
        *,
        cached_stats: tuple[CachedLineItemStats, ...],
    ) -> dict[str, dict[str, "Snapshot | None"]]:
        """Return near-real-time delivery snapshots using cached GAM line item stats.

        Uses stats stored in the GAMLineItem table (synced every ~15 minutes by the
        background sync job). The staleness is derived from the last_synced timestamp.
        """
        from datetime import UTC

        from src.core.schemas import DeliveryStatus, Snapshot

        result: dict[str, dict[str, Snapshot | None]] = {}
        now = datetime.now(UTC)

        line_items = {row.line_item_id: row for row in cached_stats}

        for media_buy_id, package_id, line_item_id in package_refs:
            if line_item_id is None or line_item_id not in line_items:
                result.setdefault(media_buy_id, {})[package_id] = None
                continue

            li = line_items[line_item_id]
            impressions = float(li.stats_impressions or 0)
            clicks = float(li.stats_clicks or 0) if li.stats_clicks else None

            # Compute spend from impressions and cost_per_unit.
            # TODO: add CPC (clicks * cost_per_unit) and flat-rate spend calculation.
            if li.cost_per_unit and li.cost_type in ("CPM", "VCPM"):
                spend = impressions / 1000.0 * float(li.cost_per_unit)
            else:
                spend = 0.0

            # Staleness from last_synced timestamp
            last_synced = li.last_synced
            if last_synced.tzinfo is None:
                last_synced = last_synced.replace(tzinfo=UTC)
            staleness_seconds = max(0, int((now - last_synced).total_seconds()))

            # Delivery status from GAM line item status
            gam_status = (li.status or "").upper()
            if gam_status in ("DELIVERING", "READY"):
                if impressions == 0 and staleness_seconds > 900:
                    delivery_status = DeliveryStatus.not_delivering
                else:
                    delivery_status = DeliveryStatus.delivering
            elif gam_status in ("COMPLETED",):
                delivery_status = DeliveryStatus.completed
            elif gam_status in ("EXHAUSTED",):
                delivery_status = DeliveryStatus.budget_exhausted
            else:
                delivery_status = None

            snapshot = Snapshot(
                as_of=last_synced,
                impressions=impressions,
                spend=spend,
                clicks=clicks,
                delivery_status=delivery_status,
                staleness_seconds=staleness_seconds,
            )
            result.setdefault(media_buy_id, {})[package_id] = snapshot

        return result

    def update_media_buy(
        self,
        media_buy_id: str,
        action: str,
        package_id: str | None,
        budget: int | float | None,
        today: datetime,
        *,
        packages: Sequence[StoredPackage],
        already_approved: bool = False,
        expected_goal_units: int | None = None,
    ) -> AdapterUpdateResult:
        """Update a media buy in GAM.

        Line item ids, pricing and spend come from *packages*, which the update tool reads
        inside its unit of work; this opens no session (#2647).
        """
        # Admin-only actions
        admin_only_actions = ["approve_order"]

        # Check if action requires admin privileges
        if action in admin_only_actions and not self._is_admin_principal():
            raise AdCPAuthorizationError()

        # Check if manual approval is required for media buy updates
        if self._requires_manual_approval("update_media_buy") and not already_approved:
            self.log("[yellow]Manual approval mode - creating workflow step for media buy update approval[/yellow]")

            # Create approval workflow step for the update action
            step_id = self.workflow_manager.create_approval_workflow_step(media_buy_id, f"update_media_buy_{action}")

            if step_id:
                # Manual approval success - no errors
                return AdapterUpdateResult(
                    media_buy_id=media_buy_id,
                    affected_packages=[],  # List of package_ids affected by update
                )
            else:
                raise AdCPWorkflowError()

        # Check for activate_order action with guaranteed items
        if action == "activate_order":
            # Check if order has guaranteed line items
            has_guaranteed, item_types = self._check_order_has_guaranteed_items(media_buy_id)
            if has_guaranteed:
                self.log("[yellow]Order contains guaranteed line items - creating activation workflow step[/yellow]")

                # Create activation workflow step
                step_id = self.workflow_manager.create_activation_workflow_step(media_buy_id, [])

                if step_id:
                    # Activation workflow created - success (no errors)
                    return AdapterUpdateResult(
                        media_buy_id=media_buy_id,
                        affected_packages=[],
                    )
                else:
                    raise AdCPActivationWorkflowError()

        # Handle package budget updates
        if action == "update_package_budget" and package_id and budget is not None:
            # Validate budget is positive (security: prevent negative/zero budgets)
            if budget <= 0:
                self.log(f"[red]Invalid budget value: {budget} (must be positive)[/red]")
                raise AdCPValidationError(
                    field="budget",
                    details=ValidationDetails(rejected_value=str(budget)),
                )

            self.log(f"[GAM] Updating package {package_id} budget to {budget} (with delivery validation)")

            # No below-spend refusal here: it compared against a package_config key nothing
            # writes, so the spend it read was always 0 and it never fired. A spend rule
            # belongs in the update tool's budget validation, before any ad-server call.
            stored = stored_package(packages, media_buy_id, package_id)

            platform_line_item_id = stored.platform_line_item_id
            if not platform_line_item_id:
                self.log(f"[red]Package {package_id} has no platform_line_item_id - cannot sync to GAM[/red]")
                raise AdCPValidationError(
                    details=ValidationDetails(package_id=package_id),
                )

            # Sync budget change to GAM line item
            self.log(f"[GAM] Syncing budget change to GAM line item {platform_line_item_id}")
            update_budget = self.orders_manager.update_line_item_budget
            if expected_goal_units is not None:
                update_budget = partial(update_budget, expected_goal_units=expected_goal_units)
            success = update_budget(
                line_item_id=platform_line_item_id,
                new_budget=float(budget),
                pricing_model=stored.pricing_model,
                currency=stored.currency,
            )

            if not success:
                self.log(f"[red]Failed to update GAM line item {platform_line_item_id} budget[/red]")
                raise AdCPGamUpdateError(
                    details=AdapterFailureDetails(package_id=package_id, line_item_id=platform_line_item_id),
                )

            # The seller's record of the budget is the package's budget column, which the
            # update tool writes inside its unit of work once this returns. A second copy in
            # package_config, committed here in a session of its own, survived a refusal of
            # the same request and disagreed with the column (#2647).
            self.log(f"✓ Updated package {package_id} budget to ${budget} in GAM")

            return AdapterUpdateResult(
                media_buy_id=media_buy_id,
                affected_packages=[],  # Required by AdCP spec
            )

        # Handle pause/resume actions
        if action in ["pause_package", "resume_package", "pause_media_buy", "resume_media_buy"]:
            # Determine if we're pausing or resuming
            is_pause = action.startswith("pause_")
            new_status = "PAUSED" if is_pause else "READY"
            action_verb = "Pausing" if is_pause else "Resuming"

            # Package-level actions
            if action in ["pause_package", "resume_package"]:
                if not package_id:
                    raise AdCPValidationError(
                        field="package_id",
                        details=ValidationDetails(rejected_value=action),
                    )

                platform_line_item_id = stored_package(packages, media_buy_id, package_id).platform_line_item_id
                if not platform_line_item_id:
                    raise AdCPValidationError(
                        details=ValidationDetails(package_id=package_id),
                    )

                # Update status in GAM
                self.log(f"[GAM] {action_verb} line item {platform_line_item_id}")
                if is_pause:
                    success = self.orders_manager.pause_line_item(platform_line_item_id)
                else:
                    success = self.orders_manager.resume_line_item(platform_line_item_id)

                if not success:
                    raise AdCPGamUpdateError(
                        details=AdapterFailureDetails(package_id=package_id, line_item_id=platform_line_item_id),
                    )

                self.log(f"✓ {action_verb} package {package_id} in GAM")

                # Return affected package with paused state
                affected_package = AffectedPackage(
                    package_id=package_id,
                    paused=is_pause,  # True if paused, False if resumed
                )

                return AdapterUpdateResult(
                    media_buy_id=media_buy_id,
                    affected_packages=[affected_package],
                )

            # Media buy-level actions (pause/resume all packages)
            elif action in ["pause_media_buy", "resume_media_buy"]:
                if not packages:
                    raise AdCPPackageNotFoundError(
                        details=EntityRefDetails(media_buy_id=media_buy_id),
                    )

                # Pause/resume each package's line item
                failed_items = []
                for pkg in packages:
                    platform_line_item_id = pkg.platform_line_item_id
                    if not platform_line_item_id:
                        failed_items.append({"id": pkg.package_id, "reason": "No GAM line item ID"})
                        continue

                    self.log(f"[GAM] {action_verb} line item {platform_line_item_id} (package {pkg.package_id})")
                    if is_pause:
                        success = self.orders_manager.pause_line_item(platform_line_item_id)
                    else:
                        success = self.orders_manager.resume_line_item(platform_line_item_id)

                    if not success:
                        failed_items.append(
                            {"id": pkg.package_id, "reason": f"GAM line item {platform_line_item_id} update failed"}
                        )

                if failed_items:
                    # The GAM line-item id the replaced prose named is an internal
                    # platform id, so it rides internal_detail via the log above
                    # rather than the buyer's envelope. What the buyer needs is which
                    # of THEIR packages failed, and that the failure was an ad-server
                    # update -- both of which the code and subject carry.
                    raise AdCPBulkUpdateError(
                        details=AdapterFailureDetails(
                            media_buy_id=media_buy_id,
                            problems=[
                                ErrorProblem(
                                    code=AppErrorCode.AD_SERVER_UPDATE_FAILED,
                                    subject_type="package",
                                    subject_id=str(item["id"]),
                                )
                                for item in failed_items
                            ],
                        ),
                    )

                self.log(f"✓ {action_verb} all {len(packages)} packages in media buy {media_buy_id}")

                # Return all affected packages with paused state
                affected_packages_list = [
                    AffectedPackage(
                        package_id=pkg.package_id,
                        paused=is_pause,  # True if paused, False if resumed
                    )
                    for pkg in packages
                ]

                return AdapterUpdateResult(
                    media_buy_id=media_buy_id,
                    affected_packages=affected_packages_list,
                )

            # Should not reach here - both pause/resume branches return above
            return AdapterUpdateResult(
                media_buy_id=media_buy_id,
                affected_packages=[],
            )

        # Explicit failure for unsupported actions (no silent success)
        self.log(f"[red]Unsupported action '{action}' for GAM adapter[/red]")
        raise AdCPCapabilityNotSupportedError(
            details=CapabilityRefusalDetails(
                capability="update_action",
                rejected_value=action,
                accepted_values=["approve_order", "activate_order", "update_package_budget"],
            ),
        )

    def validate_product_config(self, config: dict[str, Any]) -> tuple[bool, str | None]:
        """Validate GAM-specific product configuration."""
        required_fields = ["network_code", "advertiser_id"]

        for field in required_fields:
            if not config.get(field):
                return False, f"Missing required field: {field}"

        return True, None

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
