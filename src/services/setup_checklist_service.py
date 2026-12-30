"""Setup checklist service for tracking tenant onboarding progress.

This service tracks completion of required, recommended, and optional setup tasks
to help new users understand what they need to do before taking their first order.
"""

import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, NoReturn

from sqlalchemy.orm import Session

from src.adapters import gam
from src.adapters.base import AxeKeys
from src.core.adapter_factory import AdServerConnection, connections_configured, seller_connections
from src.core.config import get_settings
from src.core.database.database_session import get_db_session
from src.core.database.models import (
    CurrencyLimit,
    GAMInventory,
    Product,
    Tenant,
)
from src.core.database.repositories.principal_lookup import count_principals_by_tenant
from src.core.database.repositories.publisher import (
    NO_PUBLISHERS,
    AuthorizedCounts,
    count_authorized_by_tenant,
)
from src.core.database.repositories.signing_key import SigningKeyRepository
from src.core.database.repositories.tenant_counts import count_by_tenant
from src.core.database.repositories.tenant_lookup import TenantLookupRepository
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas.advertising_policy import AdvertisingPolicy
from src.core.signing.posture import KeyBacking, signing_key_backed
from src.services.ai.config import SellerAIConfig, TenantAIConfig
from src.services.ai.factory import seller_ai_enabled, tenant_ai_enabled

logger = logging.getLogger(__name__)


def _axe_key_lines(axe: AxeKeys) -> list[str]:
    """The AXE keys *axe* sets, one ``"<label>: <key>"`` line each."""
    keys = {"Include": axe.include, "Exclude": axe.exclude, "Macro": axe.macro}
    return [f"{label}: {key}" for label, key in keys.items() if key]


def _ad_server_settings_url(tenant_id: str) -> str:
    """The ad-server section of the seller's settings: where its ad server is configured."""
    return f"/tenant/{tenant_id}/settings#adserver"


def _axe_keys_task(tenant_id: str, connections: tuple[AdServerConnection, ...]) -> "SetupTask | None":
    """The AXE segment keys task: complete when each connection whose ad server carries AXE keys holds all three.

    ``None`` when no connection's ad server carries AXE keys (``axe_keys()`` answers ``None``):
    the seller has nothing to set, so the checklist asks nothing. AXE (Audience Exchange)
    targeting is part of the AdCP protocol specification; it is recommended, not required, so
    media buys can be created without it.

    The keys are set in the targeting browser, which refuses a seller whose ad server is not
    configured (``route_connection``). The task links there by the same rule
    (``connections_configured``), and to the ad-server settings until then.
    """
    carried = [axe for connection in connections if (axe := connection.settings.axe_keys()) is not None]
    if not carried:
        return None
    per_connection = [_axe_key_lines(axe) for axe in carried]
    axe_keys_configured = all(len(lines) == 3 for lines in per_connection)
    return SetupTask(
        key="axe_segment_keys",
        name="AXE Segment Keys",
        description="Configure custom targeting keys for AXE audience segments (recommended for AdCP compliance)",
        is_complete=axe_keys_configured,
        action_url=(
            f"/tenant/{tenant_id}/targeting"
            if connections_configured(connections)
            else _ad_server_settings_url(tenant_id)
        ),
        details="; ".join(
            ", ".join(lines)
            if axe_keys_configured
            else f"Configure all three keys: include, exclude, macro ({len(lines)}/3 configured)"
            for lines in per_connection
        ),
    )


def _is_multi_tenant_mode() -> bool:
    """Check if running in multi-tenant mode.

    In multi-tenant mode (ADCP_MULTI_TENANT=true), SSO is optional because
    the platform manages authentication centrally.

    In single-tenant mode, SSO is critical because each deployment needs
    its own authentication configuration.
    """
    return not get_settings().runtime.is_single_tenant


def _custom_domain_task(tenant_id: str, virtual_host: str) -> "SetupTask":
    """The "Custom Domain (CNAME)" task for a tenant served at *virtual_host*.

    A custom domain is a host that DIFFERS from the one this deployment declares for
    itself. Every tenant declares a host — ``tenants.virtual_host`` is mandatory — so the
    presence of one says nothing about whether an operator configured it; the only host
    nobody chose is the one ``deployment_virtual_host`` derives, which the demo command
    stores verbatim when its operator names no host (#1845, #2260).

    A deployment that declares no host of its own has no default for a tenant to be sitting
    on, so every tenant's host was stated by somebody and the task is done.

    One function, because the live path and the dashboard's pre-fetched path both build this
    task and a second copy is how they would come to disagree.
    """
    from src.core.agent_identity import deployment_virtual_host

    deployment_host = deployment_virtual_host()
    is_custom = deployment_host is None or virtual_host.lower() != deployment_host.lower()
    return SetupTask(
        key="tenant_cname",
        name="Custom Domain (CNAME)",
        description="Configure custom domain for your sales agent",
        is_complete=is_custom,
        action_url=f"/tenant/{tenant_id}/settings#account",
        details=(f"Using {virtual_host}" if is_custom else f"Using this deployment's own host ({virtual_host})"),
    )


def _ai_features_task(tenant_id: str, tenant: Tenant) -> "SetupTask":
    """The optional "AI Features" task: done when the seller's own AI configuration can run.

    ``tenant_ai_enabled`` resolves through ``TenantAIConfig.from_tenant`` (``ai_config``
    first, the legacy ``gemini_api_key`` column second), the same answer the AI steps act
    on. Reading the legacy column alone kept this task incomplete for every seller who
    configured AI under Integrations -> AI Services, which writes ``ai_config`` (#2224).

    No platform fallback: the task asks the seller to configure their own key, and the
    advertising policy check runs only on it. A keyless row (what the AI Services form
    stores when the key field is left blank) does not count.

    One function, because the live path and the dashboard's pre-fetched path both build this
    task and a second copy is how they would come to disagree.
    """
    ai_configured = tenant_ai_enabled(tenant, platform_fallback=False)
    return SetupTask(
        key="ai_provider_key",
        name="AI Features",
        description="Enable AI-assisted product recommendations and creative policy checks",
        is_complete=ai_configured,
        action_url=f"/tenant/{tenant_id}/settings#integrations",
        details=(
            "AI features enabled" if ai_configured else "Optional: Configure an AI provider API key for AI features"
        ),
    )


#: The critical task a tenant completes by saving an advertising policy; ``get_products``
#: refuses with exactly this key until it does (:func:`require_advertising_policy`).
ADVERTISING_POLICY_TASK = "advertising_policy"


def _advertising_policy_task(
    tenant_id: str, policy: AdvertisingPolicy | None, seller_ai: SellerAIConfig
) -> "SetupTask":
    """The critical "Advertising Policy" task: done when the saved policy can be enforced.

    Incomplete while the tenant has saved no policy (``None``), and while the saved policy
    turns checks on but the seller has no AI configuration of its own that can run them:
    a check that cannot run is a policy the seller believes is enforced and is not. "Can
    run" is the ``ai_provider_key`` task's answer (``seller_ai_enabled`` without the
    platform fallback), the same seller-only rule the check itself runs on. Owner
    decision, #2694 and #2698.

    Takes the policy and the resolved AI configuration rather than a row, because the
    dashboard holds the ORM row and ``get_products`` holds a ``TenantContext``: one
    function, so the two cannot come to disagree.
    """
    if policy is None:
        is_complete, details = False, "No advertising policy saved"
    elif policy.enabled and not seller_ai_enabled(seller_ai, platform_fallback=False):
        is_complete, details = False, "Policy checks are on, but no AI provider of your own is configured to run them"
    else:
        is_complete = True
        details = "Briefs are checked against your policy" if policy.enabled else "Briefs are accepted without checks"
    return SetupTask(
        key=ADVERTISING_POLICY_TASK,
        name="Advertising Policy",
        description="Save an advertising policy: buyers get no products until you do",
        is_complete=is_complete,
        action_url=f"/tenant/{tenant_id}/policy",
        details=details,
    )


# Simple time-based cache for setup status (5 minute TTL)
_setup_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 300  # 5 minutes


class SetupTask:
    """Represents a single setup task with status and metadata."""

    def __init__(
        self,
        key: str,
        name: str,
        description: str,
        is_complete: bool,
        action_url: str | None = None,
        details: str | None = None,
    ):
        self.key = key
        self.name = name
        self.description = description
        self.is_complete = is_complete
        self.action_url = action_url
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "key": self.key,
            "name": self.name,
            "description": self.description,
            "is_complete": self.is_complete,
            "action_url": self.action_url,
            "details": self.details,
        }


class SetupChecklistService:
    """Service for checking tenant setup completion status."""

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id

    @staticmethod
    def get_bulk_setup_status(
        connections: Mapping[str, tuple[AdServerConnection, ...]],
    ) -> dict[str, dict[str, Any]]:
        """Get setup status for multiple tenants efficiently with bulk queries.

        Uses a simple time-based cache (5 minute TTL) to avoid expensive queries
        for dashboard views. Cache is cleared on tenant updates.

        Args:
            connections: Each tenant to check, with its ad-server connections as the caller read
                them (``Sellers.connections``, from the factory's ``seller_ad_servers`` over the
                records it holds). A tenant whose ad server cannot be resolved is the caller's to
                report: it has no checklist.

        Returns:
            Dict mapping tenant_id to setup status dict (same format as get_setup_status)
        """
        tenant_ids = list(connections)
        if not tenant_ids:
            return {}

        # Check cache and separate cached vs uncached tenant IDs
        now = time.time()
        results = {}
        uncached_ids = []

        for tenant_id in tenant_ids:
            if tenant_id in _setup_status_cache:
                timestamp, cached_status = _setup_status_cache[tenant_id]
                if now - timestamp < _CACHE_TTL_SECONDS:
                    results[tenant_id] = cached_status
                else:
                    # Cache expired
                    uncached_ids.append(tenant_id)
            else:
                uncached_ids.append(tenant_id)

        # If all tenants were cached, return early
        if not uncached_ids:
            return results

        with get_db_session() as session:
            fresh = SetupChecklistService._statuses(session, uncached_ids, connections)
        for tenant_id, status in fresh.items():
            _setup_status_cache[tenant_id] = (now, status)
            results[tenant_id] = status
        return results

    @staticmethod
    def _statuses(
        session: Session, tenant_ids: list[str], connections: Mapping[str, tuple[AdServerConnection, ...]]
    ) -> dict[str, dict[str, Any]]:
        """The checklist of each tenant among *tenant_ids*, from one grouped count per metric: the one
        place a checklist is built, for one tenant's page and for many tenants' index alike.

        *connections* are each tenant's ad-server connections, as the caller read them.
        A tenant id with no tenant is left out.
        """
        now_utc = datetime.now(UTC)
        tenants = TenantLookupRepository(session).find_by_ids(tenant_ids)
        currency_counts = count_by_tenant(session, CurrencyLimit.tenant_id, tenant_ids)
        budget_limit_counts = count_by_tenant(
            session,
            CurrencyLimit.tenant_id,
            tenant_ids,
            CurrencyLimit.max_daily_package_spend.isnot(None),
        )
        authorized_counts = count_authorized_by_tenant(session, tenant_ids, now_utc)
        gam_inventory_counts = count_by_tenant(session, GAMInventory.tenant_id, tenant_ids)
        product_counts = count_by_tenant(session, Product.tenant_id, tenant_ids)
        principal_counts = count_principals_by_tenant(session, tenant_ids)
        return {
            tenant_id: SetupChecklistService(tenant_id)._build_status_from_data(
                tenant=tenant,
                connections=connections[tenant_id],
                currency_count=currency_counts.get(tenant_id, 0),
                budget_limit_count=budget_limit_counts.get(tenant_id, 0),
                authorized=authorized_counts.get(tenant_id, NO_PUBLISHERS),
                gam_inventory_count=gam_inventory_counts.get(tenant_id, 0),
                product_count=product_counts.get(tenant_id, 0),
                principal_count=principal_counts.get(tenant_id, 0),
                # Through the repository, per tenant: the signing-key selectors are tenant-scoped by
                # construction, where a grouped select(SigningKey) here would be the raw query the
                # repository layer exists to keep in one place.
                key_backing=signing_key_backed(SigningKeyRepository(session, tenant_id), now=now_utc),
            )
            for tenant_id, tenant in tenants.items()
        }

    @staticmethod
    def clear_cache(tenant_id: str | None = None):
        """Clear setup status cache for a specific tenant or all tenants.

        Args:
            tenant_id: Specific tenant to clear, or None to clear all
        """
        if tenant_id:
            _setup_status_cache.pop(tenant_id, None)
        else:
            _setup_status_cache.clear()

    def get_setup_status(self) -> dict[str, Any]:
        """Get complete setup status with all tasks categorized.

        Returns:
            Dict with critical, recommended, optional tasks and overall progress.

        Raises:
            TenantNotConfiguredError: The seller has no ad server, or an unknown one: nothing
                answers "not configured" in its place (owner ruling 2026-12-20).
            AdCPConfigurationError: The ad server's stored settings do not validate.
        """
        # Read before the checklist opens its session: the factory opens its own (#1644).
        connections = {self.tenant_id: seller_connections(self.tenant_id)}
        with get_db_session() as session:
            status = self._statuses(session, [self.tenant_id], connections).get(self.tenant_id)
        if status is None:
            raise ValueError(f"Tenant {self.tenant_id} not found")
        return status

    def _build_status_from_data(
        self,
        tenant: Tenant,
        connections: tuple[AdServerConnection, ...],
        currency_count: int,
        budget_limit_count: int,
        authorized: AuthorizedCounts,
        gam_inventory_count: int,
        product_count: int,
        principal_count: int,
        key_backing: KeyBacking,
    ) -> dict[str, Any]:
        """Build setup status from pre-fetched data (used by bulk query).

        Args:
            tenant: Tenant object
            connections: The seller's ad-server connections; its ad server is configured when each
                connection's settings are (``is_configured``)
            currency_count: Number of currency limits
            budget_limit_count: Number of currency limits with budget controls
            authorized: What the tenant's publishers' stored files authorize now
            gam_inventory_count: Number of GAM inventory items
            product_count: Number of products
            principal_count: Number of principals
            key_backing: Whether this tenant's own signing keys back signing and
                publication (``src.core.signing.posture.signing_key_backed``)

        Returns:
            Dict with same format as get_setup_status()
        """
        # Build tasks using pre-fetched counts (no session queries)
        critical_tasks = self._build_critical_tasks(
            tenant,
            connections_configured(connections),
            currency_count,
            authorized,
            gam_inventory_count,
            product_count,
            principal_count,
        )
        recommended_tasks = self._build_recommended_tasks(tenant, connections, budget_limit_count, currency_count)
        optional_tasks = self._build_optional_tasks(tenant, currency_count, key_backing)

        # Calculate progress
        all_tasks = critical_tasks + recommended_tasks + optional_tasks
        completed = sum(1 for task in all_tasks if task.is_complete)
        total = len(all_tasks)
        progress_percent = int(completed / total * 100) if total > 0 else 0

        # Check if ready for first order
        critical_complete = all(task.is_complete for task in critical_tasks)

        return {
            "progress_percent": progress_percent,
            "completed_count": completed,
            "total_count": total,
            "ready_for_orders": critical_complete,
            "critical": [task.to_dict() for task in critical_tasks],
            "recommended": [task.to_dict() for task in recommended_tasks],
            "optional": [task.to_dict() for task in optional_tasks],
        }

    def _ad_server_task(self, tenant: Tenant, ad_server_configured: bool) -> SetupTask:
        """The ad-server task: complete once the seller's ad server is configured.

        *ad_server_configured* is the adapter settings' answer (``is_configured``): GAM is configured
        once it has a network code and a credential, the mock only in a testing deployment. A
        seller with no ad server has no checklist: it is refused before one is built. The details
        name the stored type.
        """
        if ad_server_configured:
            config_details = f"{tenant.adapter_type} configured - Test connection to verify"
        else:
            config_details = f"{tenant.adapter_type} adapter - verify configuration"
        ad_server_fully_configured = ad_server_configured
        return SetupTask(
            key="ad_server_connected",
            name="⚠️ Ad Server Configuration",
            description="BLOCKER: Configure and test ad server connection before proceeding with other setup",
            is_complete=ad_server_fully_configured,
            action_url=_ad_server_settings_url(self.tenant_id),
            details=config_details,
        )

    def _inventory_task(self, tenant: Tenant, gam_inventory_count: int) -> SetupTask:
        """The inventory task, for a tenant whose ad server is configured.

        GAM inventory is synced from Google Ad Manager; any other is shown complete with a note.
        """
        # FIXME(#2932): setup and readiness ask which ad server the record names; the adapter answers instead.
        # ast-grep-ignore: no-ad-server-id-branch
        if tenant.adapter_type == gam.ID:
            inventory_synced = gam_inventory_count > 0
            return SetupTask(
                key="inventory_synced",
                name="Inventory Sync",
                description="Sync ad units and placements from ad server",
                is_complete=inventory_synced,
                action_url=f"/tenant/{self.tenant_id}/settings#inventory",
                details=(
                    f"{gam_inventory_count:,} inventory items synced"
                    if inventory_synced
                    else "No inventory synced from ad server"
                ),
            )
        return SetupTask(
            key="inventory_synced",
            name="Inventory Configuration",
            description="Inventory configuration - check adapter documentation",
            is_complete=True,
            action_url=None,
            details=f"{tenant.adapter_type} adapter - verify inventory configuration requirements",
        )

    def _authorized_properties_task(self, authorized: AuthorizedCounts) -> SetupTask:
        """The authorized-properties task from what the publishers' stored files authorize now.

        A publisher whose stored file is past the 24-hour freshness window authorizes nothing
        until a fetch succeeds (managed-networks.mdx :623-626); the task says so, so an
        operator whose seeded or fetched publishers went stale learns why they stopped
        authorizing.
        """
        if authorized.properties > 0:
            details = f"{authorized.properties} properties from {authorized.publishers} authorizing publishers"
        else:
            details = "Add publishers and refresh them to read their properties"
        if authorized.stale:
            details += (
                f". {authorized.stale} publisher(s) stopped authorizing this agent: their stored adagents.json "
                "is older than 24 hours. Sync publishers to fetch them again"
            )
        return SetupTask(
            key="authorized_properties",
            name="Authorized Properties",
            description="Add publishers whose adagents.json authorizes this sales agent",
            is_complete=authorized.properties > 0,
            action_url=f"/tenant/{self.tenant_id}/inventory#publishers-pane",
            details=details,
        )

    def _build_critical_tasks(
        self,
        tenant: Tenant,
        ad_server_configured: bool,
        currency_count: int,
        authorized: AuthorizedCounts,
        gam_inventory_count: int,
        product_count: int,
        principal_count: int,
    ) -> list[SetupTask]:
        """Build critical tasks from pre-fetched data (no session queries)."""
        tasks = []

        # 1. Ad Server Configuration
        ad_server_task = self._ad_server_task(tenant, ad_server_configured)
        ad_server_fully_configured = ad_server_task.is_complete
        tasks.append(ad_server_task)

        # 2. SSO Configuration - Critical for single-tenant deployments, optional for multi-tenant
        if not _is_multi_tenant_mode():
            auth_config = tenant.auth_config
            sso_enabled = bool(auth_config and auth_config.oidc_enabled)
            setup_mode_disabled = bool(not tenant.auth_setup_mode) if hasattr(tenant, "auth_setup_mode") else False

            sso_details = (
                "SSO enabled and setup mode disabled"
                if sso_enabled and setup_mode_disabled
                else ("SSO enabled but setup mode still active" if sso_enabled else "SSO not configured")
            )

            tasks.append(
                SetupTask(
                    key="sso_configuration",
                    name="⚠️ Single Sign-On (SSO)",
                    description="CRITICAL: Configure SSO and disable setup mode for production security",
                    is_complete=sso_enabled and setup_mode_disabled,
                    action_url=f"/tenant/{self.tenant_id}/users",
                    details=sso_details,
                )
            )

        # 3. Currency Limits - Only show after ad server is configured
        if ad_server_fully_configured:
            tasks.append(
                SetupTask(
                    key="currency_limits",
                    name="Currency Configuration",
                    description="At least one currency must be configured for media buys",
                    is_complete=currency_count > 0,
                    action_url=f"/tenant/{self.tenant_id}/settings#business-rules",
                    details=(
                        f"{currency_count} currencies configured" if currency_count > 0 else "No currencies configured"
                    ),
                )
            )

        # 4. Authorized Properties: what the publishers' stored adagents.json files authorize now
        # (pre-fetched).
        tasks.append(self._authorized_properties_task(authorized))

        # 4. Inventory Synced - Only show after ad server is configured
        if ad_server_fully_configured:
            tasks.append(self._inventory_task(tenant, gam_inventory_count))

        # 5. Products Created - Only show after ad server is configured
        if ad_server_fully_configured:
            tasks.append(
                SetupTask(
                    key="products_created",
                    name="Products",
                    description="Create at least one advertising product",
                    is_complete=product_count > 0,
                    action_url=f"/tenant/{self.tenant_id}/products",
                    details=f"{product_count} products created" if product_count > 0 else "No products created",
                )
            )

        # 6. Principals Created
        tasks.append(
            SetupTask(
                key="principals_created",
                name="Advertisers (Principals)",
                description="Create principals for advertisers who will buy inventory",
                is_complete=principal_count > 0,
                action_url=f"/tenant/{self.tenant_id}/settings#advertisers",
                details=(
                    f"{principal_count} advertisers configured" if principal_count > 0 else "No advertisers configured"
                ),
            )
        )

        # 7. Advertising Policy
        tasks.append(
            _advertising_policy_task(self.tenant_id, tenant.advertising_policy, TenantAIConfig.from_tenant(tenant))
        )

        return tasks

    def _build_recommended_tasks(
        self,
        tenant: Tenant,
        connections: tuple[AdServerConnection, ...],
        budget_limit_count: int,
        currency_count: int,
    ) -> list[SetupTask]:
        """Build recommended tasks from pre-fetched data (no session queries)."""
        tasks = []

        # 1. Tenant Name (important for branding)
        # Default names that indicate user hasn't customized
        default_names = {"default", "Test Sales Agent", "My Sales Agent", "Demo Sales Agent"}
        has_custom_name = bool(tenant.name and tenant.name not in default_names and tenant.name != tenant.tenant_id)
        tasks.append(
            SetupTask(
                key="tenant_name",
                name="Account Name",
                description="Set a display name for your sales agent",
                is_complete=has_custom_name,
                action_url=f"/tenant/{self.tenant_id}/settings#account",
                details=f"Using '{tenant.name}'" if has_custom_name else "Using default name",
            )
        )

        # 2. Creative Approval Guidelines
        # Only count as configured if user has set auto-approve formats (explicit configuration)
        # Default human_review_required=True doesn't count as "configured"
        has_approval_config = bool(tenant.auto_approve_format_ids)
        tasks.append(
            SetupTask(
                key="creative_approval_guidelines",
                name="Creative Approval Guidelines",
                description="Configure auto-approval rules and manual review settings",
                is_complete=has_approval_config,
                action_url=f"/tenant/{self.tenant_id}/settings#business-rules",
                details=(
                    "Auto-approval formats configured"
                    if has_approval_config
                    else "Using default (manual review required)"
                ),
            )
        )

        # 3. Naming Conventions
        # Only count line_item_name_template as custom (order_name_template has server_default)
        has_custom_naming = bool(tenant.line_item_name_template)
        tasks.append(
            SetupTask(
                key="naming_conventions",
                name="Naming Conventions",
                description="Customize order and line item naming templates",
                is_complete=has_custom_naming,
                action_url=f"/tenant/{self.tenant_id}/settings#business-rules",
                details="Custom templates configured" if has_custom_naming else "Using default naming templates",
            )
        )

        # 3. Budget Controls
        has_budget_limits = budget_limit_count > 0
        tasks.append(
            SetupTask(
                key="budget_controls",
                name="Budget Controls",
                description="Set maximum daily budget limits for safety",
                is_complete=has_budget_limits,
                action_url=f"/tenant/{self.tenant_id}/settings#business-rules",
                details=(
                    f"{budget_limit_count} currency limit(s) with daily budget controls"
                    if has_budget_limits
                    else "Budget limits can be set per currency"
                ),
            )
        )

        # 4. AXE Segment Keys Configuration (RECOMMENDED - part of AdCP spec), for an ad server that carries them
        if (axe_task := _axe_keys_task(self.tenant_id, connections)) is not None:
            tasks.append(axe_task)

        # 5. Slack Integration
        slack_configured = bool(tenant.slack_webhook_url)
        tasks.append(
            SetupTask(
                key="slack_integration",
                name="Slack Integration",
                description="Configure Slack webhooks for order notifications",
                is_complete=slack_configured,
                action_url=f"/tenant/{self.tenant_id}/settings#integrations",
                details="Slack notifications enabled" if slack_configured else "No Slack integration",
            )
        )

        # 6. Custom Domain
        tasks.append(_custom_domain_task(self.tenant_id, tenant.virtual_host))

        return tasks

    def _build_optional_tasks(self, tenant: Tenant, currency_count: int, key_backing: KeyBacking) -> list[SetupTask]:
        """Build optional tasks from pre-fetched data (no session queries)."""
        tasks = []

        # SSO Configuration - Optional in multi-tenant mode (platform manages auth centrally)
        # In single-tenant mode, SSO is critical and shown there instead
        if _is_multi_tenant_mode():
            auth_config = tenant.auth_config
            sso_enabled = bool(auth_config and auth_config.oidc_enabled)
            setup_mode_disabled = bool(not tenant.auth_setup_mode) if hasattr(tenant, "auth_setup_mode") else False

            sso_details = (
                "SSO enabled and setup mode disabled"
                if sso_enabled and setup_mode_disabled
                else ("SSO enabled but setup mode still active" if sso_enabled else "SSO not configured")
            )

            tasks.append(
                SetupTask(
                    key="sso_configuration",
                    name="Single Sign-On (SSO)",
                    description="Configure tenant-specific SSO authentication",
                    is_complete=sso_enabled and setup_mode_disabled,
                    action_url=f"/tenant/{self.tenant_id}/users",
                    details=sso_details,
                )
            )

        # 1. Signals Discovery Agent
        signals_enabled = tenant.enable_axe_signals or False
        tasks.append(
            SetupTask(
                key="signals_agent",
                name="Signals Discovery Agent",
                description="Enable AXE signals for advanced targeting",
                is_complete=signals_enabled,
                action_url=f"/tenant/{self.tenant_id}/settings#integrations",
                details="AXE signals enabled" if signals_enabled else "AXE signals not configured",
            )
        )

        # 2. AI Features (Optional - Tenant-Specific)
        tasks.append(_ai_features_task(self.tenant_id, tenant))

        # 3. Message Signing Key
        tasks.append(self._signing_key_task(key_backing))

        # 4. Multiple Currencies
        multiple_currencies = currency_count > 1
        tasks.append(
            SetupTask(
                key="multiple_currencies",
                name="Multiple Currencies",
                description="Support international advertisers with EUR, GBP, etc.",
                is_complete=multiple_currencies,
                action_url=f"/tenant/{self.tenant_id}/settings#business-rules",
                details=(
                    f"{currency_count} currencies supported" if multiple_currencies else "Only 1 currency configured"
                ),
            )
        )

        return tasks

    def _signing_key_task(self, key_backing: KeyBacking) -> SetupTask:
        """The signing-key entry, built from the ONE key-presence derivation.

        Added by salesagent-7x8t: this enumeration is the canonical list of
        provisionable per-tenant resources, and it omitted signing keys — which is
        exactly why a whole family of RFC 9421 machinery could ship with no
        provisioning path and stay invisible in the UI.

        Done-ness is ``signs`` (``SigningKeyRepository.active_at``), not merely
        ``publishes``: a tenant whose only key is inside its post-revocation grace
        window still appears in the published JWKS but can no longer sign, and
        telling an operator that is "configured" is the dishonest half of the
        distinction the two selectors exist to keep apart.

        An active key that cannot sign gets the advice for its cause (#2288), from
        :attr:`~src.core.signing.posture.ActiveKeyFault.advice`, the text the
        signing-keys page shows too. A KEK fault must not be told "provision a
        replacement": that publishes a second JWK and strands the one counterparties
        already trust. That advice is only for a published key outside its active
        window.

        One builder for both enumeration paths (per-tenant and bulk) so the two
        cannot disagree about the task's key, name or done-ness.
        """
        if key_backing.signs:
            details = "Signing key provisioned and published"
        elif key_backing.active_key_fault is not None:
            details = f"Active key {key_backing.active_kid} cannot sign. {key_backing.active_key_fault.advice}"
        elif key_backing.publishes:
            details = "Published key is revoked or not yet active — provision a replacement"
        else:
            details = "No signing key: this seller publishes an empty JWKS and cannot sign outbound webhooks"

        return SetupTask(
            key="signing_key",
            name="Message Signing Key",
            description="Provision the RFC 9421 key this seller signs with and publishes to counterparties",
            is_complete=key_backing.signs,
            action_url=f"/tenant/{self.tenant_id}/signing-keys",
            details=details,
        )

    def get_next_steps(self) -> list[dict[str, str]]:
        """Get prioritized next steps for incomplete tasks.

        Returns:
            List of next steps with title, description, and action URL.
        """
        status = self.get_setup_status()
        next_steps = []

        # Prioritize critical tasks first
        for task in status["critical"]:
            if not task["is_complete"]:
                next_steps.append(
                    {
                        "title": task["name"],
                        "description": task["description"],
                        "action_url": task["action_url"],
                        "priority": "critical",
                    }
                )

        # Then recommended tasks
        for task in status["recommended"]:
            if not task["is_complete"]:
                next_steps.append(
                    {
                        "title": task["name"],
                        "description": task["description"],
                        "action_url": task["action_url"],
                        "priority": "recommended",
                    }
                )

        # Limit to top 3 next steps
        return next_steps[:3]


# SetupIncompleteError is gone. A subclass exists to bind a code, and it bound none: it
# declared no _code, inherited CONFIGURATION_ERROR from AdCPConfigurationError, and could not
# have declared another (__new__ refuses error_code= on a class whose parent names one).
# Raise AdCPConfigurationError with ConfigurationDetails.


def get_incomplete_critical_tasks(tenant_id: str) -> list[dict[str, Any]]:
    """Get list of incomplete critical tasks for a tenant.

    Args:
        tenant_id: Tenant ID to check

    Returns:
        List of incomplete critical task dictionaries
    """
    service = SetupChecklistService(tenant_id)
    status = service.get_setup_status()
    return [task for task in status["critical"] if not task["is_complete"]]


#: The critical tasks that are preconditions for serving REAL inventory, and so do not
#: gate a SANDBOX request.
#:
#: ``ad_server_connected`` is whether the tenant's live ad server is configured, and
#: ``inventory_synced`` is whether inventory has been pulled from it -- measured, the
#: latter is incomplete only for a GAM tenant with zero ``GAMInventory`` rows; every other
#: adapter reports it complete unconditionally. Neither is a fact
#: about the buyer's request, and neither is reachable by one: AdCP 3.2.3
#: ``docs/media-buy/advanced-topics/sandbox.mdx`` says a sandbox request "MUST NOT make
#: real ad platform API calls (no real orders, line items, etc.)" and "MUST return
#: realistic response shapes with simulated data", so a readiness check about the real
#: platform's inventory cannot be a precondition for a request that will never touch it.
#:
#: EVERY OTHER CRITICAL TASK STILL GATES, and that is the same page's limit on this:
#: "MUST validate inputs the same way as production (reject invalid budgets, bad dates,
#: etc.)" and "Apply normal input validation (sandbox does not bypass validation)". So
#: ``currency_limits`` (budget validation), ``products_created``, ``principals_created``,
#: ``authorized_properties`` and ``sso_configuration`` are untouched -- a sandbox buyer
#: cannot buy a product that does not exist or in a currency the seller does not price.
#:
#: Keyed on ``key`` rather than ``name`` for the reason the raise site below already
#: records: ``inventory_synced`` has three display names for the one key.
_REAL_PLATFORM_TASKS: frozenset[str] = frozenset({"ad_server_connected", "inventory_synced"})


def validate_setup_complete(tenant_id: str, *, sandbox: bool = False) -> None:
    """Validate that tenant has completed all critical setup tasks.

    Args:
        tenant_id: Tenant ID to validate
        sandbox: whether the request references a SANDBOX account. When it does, the
            tenant's real-ad-server readiness does not gate it (see
            :data:`_REAL_PLATFORM_TASKS`); every input-validation task still does.
            Defaults to False, so a production request is graded exactly as before.

    Raises:
        AdCPConfigurationError: If critical setup tasks are incomplete
    """
    incomplete = get_incomplete_critical_tasks(tenant_id)
    if sandbox:
        incomplete = [task for task in incomplete if task["key"] not in _REAL_PLATFORM_TASKS]
    if incomplete:
        # ``key``, not ``name``: ``name`` is admin-UI display text -- two of the critical tasks
        # carry a "⚠️" prefix, and ``inventory_synced`` has three names for the one key.
        _refuse_incomplete([t["key"] for t in incomplete])


def require_advertising_policy(tenant_id: str, policy: AdvertisingPolicy | None, seller_ai: SellerAIConfig) -> None:
    """Refuse a request while the tenant's ``advertising_policy`` task is incomplete.

    ``get_products`` gates on this one task, in every buying mode: a seller that has not
    saved a policy, or saved one it cannot enforce, serves no products. The other critical
    tasks gate ``create_media_buy`` through :func:`validate_setup_complete` and not
    discovery, so this does not read them (and costs no query: the request already holds
    the policy and the resolved AI configuration).

    AdCP 3.2.7 ``enums/error-code.json`` line 137: ``CONFIGURATION_ERROR`` is "The seller's
    deployment is misconfigured in a way that prevents handling the request -- the buyer
    cannot fix it, retrying will not help, and reporting to the seller's operator is the
    only remediation."
    """
    if not _advertising_policy_task(tenant_id, policy, seller_ai).is_complete:
        _refuse_incomplete([ADVERTISING_POLICY_TASK])


def _refuse_incomplete(missing_tasks: list[str]) -> NoReturn:
    """The refusal for incomplete critical setup tasks, named by ``key``.

    No ``setup_checklist_url``. It was an f-string built at the raise site, which is recovery
    guidance authored there, and CODE_TABLE's suggestion already owns that; it also pointed
    at a seller admin path the buyer cannot open.
    """
    raise AdCPConfigurationError(details=ConfigurationDetails(missing_tasks=missing_tasks))
