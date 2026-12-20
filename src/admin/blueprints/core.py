"""Core application routes blueprint."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select

from src.adapters import gam
from src.adapters.gam.settings import OAuth
from src.admin.utils import is_super_admin, require_auth
from src.admin.utils.audit_decorator import log_admin_action
from src.admin.utils.helpers import RefusalLine, session_caller_email
from src.core.config import get_settings
from src.core.database.database_session import check_database_health, get_db_session
from src.core.database.integrity import resolve_or_write
from src.core.database.models import Tenant
from src.core.database.repositories import TenantLookupRepository
from src.core.http_utils import requested_host
from src.services.tenant_provisioning import TenantSetup, build_tenant

logger = logging.getLogger(__name__)

# Create blueprint
core_bp = Blueprint("core", __name__)


def get_tenant_from_hostname():
    """The tenant this admin request's host names, or None.

    The ONE host -> tenant lookup in the admin plane: ``public.landing`` and
    ``auth.login`` call this rather than each rebuilding it, so neither can differ about
    which host names a tenant or which tenants are eligible.

    Both steps have one owner: ``requested_host`` spells the header names
    (``src/core/http_utils.py``) and ``TenantLookupRepository`` issues the query, the same
    one ``config_loader`` routes buyer traffic with — so this honours ``is_active`` and the
    column's folding, rather than matching ``virtual_host`` as an exact string. Routing is
    routing on both planes.

    A host under ``admin.`` names the admin domain itself, not a tenant.
    """
    host = _tenant_host()
    if host is None:
        return None
    with get_db_session() as db_session:
        return TenantLookupRepository(db_session).find_active_by_virtual_host(host)


def _tenant_host() -> str | None:
    """The request's host when it could name a tenant: present and not the ``admin.`` domain."""
    host = requested_host(request.headers)
    if not host or host.startswith("admin."):
        return None
    return host


def single_tenant_admin_tenant() -> Tenant | None:
    """The tenant a single-tenant deployment's Admin UI serves, or None.

    The tenant this request's host names, else the deployment's one active tenant whatever
    its id. Nothing creates a ``default`` tenant any more (#2260): the first one comes from
    ``setup_tenant``, the demo profile (``demo``) or a super admin. None means the database
    holds no active tenant, or several and the host names none of them; the caller then
    takes the multi-tenant path (sign in, then the super admin's tenant list).
    """
    host = _tenant_host()
    with get_db_session() as db_session:
        lookup = TenantLookupRepository(db_session)
        tenant = lookup.find_active_by_virtual_host(host) if host else None
        return tenant or lookup.find_sole_active()


def render_super_admin_index():
    """Render the super admin index page showing all tenants.

    This is extracted as a helper to avoid redirect loops when admin_index()
    needs to show the same content without redirecting to index().
    """
    from datetime import timedelta

    from sqlalchemy import func
    from sqlalchemy.orm import joinedload

    from src.core.adapter_factory import registered_adapter_ids
    from src.core.database.models import AdapterConfig, MediaBuy
    from src.core.database.repositories.tenant_counts import count_by_tenant
    from src.core.exceptions import AdCPConfigurationError

    with get_db_session() as db_session:
        # Pagination
        page = request.args.get("page", 1, type=int)
        per_page = request.args.get("per_page", 50, type=int)
        per_page = min(per_page, 100)  # Max 100 per page

        # Filters
        config_filter = request.args.get("configured", "all")  # all, configured, not-configured
        activity_filter = request.args.get("activity", "all")  # all, has-activity, no-activity

        # Helper function to apply filters consistently
        def apply_tenant_filters(query, config_filter, activity_filter):
            """Apply configuration and activity filters to tenant query."""
            # Configuration filter: whether the tenant's record names an ad server the registry
            # holds (EXISTS). "not-configured" is the tenants whose row is a refusal: no record, or
            # one naming an ad server the seller cannot build.
            names_an_ad_server = Tenant.adapter_config.has(AdapterConfig.adapter_type.in_(registered_adapter_ids()))
            if config_filter == "configured":
                query = query.where(names_an_ad_server)
            elif config_filter == "not-configured":
                query = query.where(~names_an_ad_server)

            # Activity filter (use EXISTS for better performance than subquery)
            if activity_filter == "has-activity":
                query = query.where(
                    select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == Tenant.tenant_id).exists()
                )
            elif activity_filter == "no-activity":
                query = query.where(
                    ~select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == Tenant.tenant_id).exists()
                )

            return query

        # Build base query with filters
        count_stmt = select(func.count()).select_from(Tenant).where(Tenant.is_active == True)  # noqa: E712
        count_stmt = apply_tenant_filters(count_stmt, config_filter, activity_filter)

        total_tenants = db_session.scalar(count_stmt) or 0

        # Calculate pagination
        total_pages = (total_tenants + per_page - 1) // per_page if total_tenants > 0 else 1
        offset = (page - 1) * per_page

        # Eager load adapter_config to avoid N+1 queries
        stmt = select(Tenant).options(joinedload(Tenant.adapter_config)).filter_by(is_active=True).order_by(Tenant.name)

        # Apply same filters to main query
        stmt = apply_tenant_filters(stmt, config_filter, activity_filter)

        stmt = stmt.limit(per_page).offset(offset)
        tenants = db_session.scalars(stmt).all()

        tenant_ids = [t.tenant_id for t in tenants]
        ad_servers, setup_statuses = _ad_servers_and_setup(tenants)

        # Bulk fetch media buy counts (total and recent) for all tenants on this page
        thirty_days_ago = datetime.now(UTC) - timedelta(days=30)

        total_buys_counts = count_by_tenant(db_session, MediaBuy.tenant_id, tenant_ids)
        recent_buys_counts = count_by_tenant(
            db_session, MediaBuy.tenant_id, tenant_ids, MediaBuy.created_at >= thirty_days_ago
        )

        tenant_list = []
        for tenant in tenants:
            ad_server = ad_servers[tenant.tenant_id]
            refusal = RefusalLine.of_seller(ad_server) if isinstance(ad_server, AdCPConfigurationError) else None

            # Get counts from bulk queries (default to 0 if tenant has no buys)
            total_buys_count = total_buys_counts.get(tenant.tenant_id, 0)
            recent_buys_count = recent_buys_counts.get(tenant.tenant_id, 0)

            # Get setup status from bulk query results
            setup_status = setup_statuses.get(tenant.tenant_id)

            tenant_list.append(
                {
                    "tenant_id": tenant.tenant_id,
                    "name": tenant.name,
                    "subdomain": tenant.subdomain,
                    "virtual_host": tenant.virtual_host,
                    "is_active": tenant.is_active,
                    "created_at": tenant.created_at,
                    "adapter_type": tenant.adapter_type,
                    "is_gam": tenant.adapter_type == gam.ID,
                    "is_configured": refusal is None and ad_server is True,
                    "ad_server_refusal": refusal,
                    "recent_buys_count": recent_buys_count,
                    "total_buys_count": total_buys_count,
                    "has_activity": total_buys_count > 0,
                    "setup_status": setup_status,
                }
            )

    # Get environment info for URL generation
    runtime = get_settings().runtime
    is_production = runtime.is_production
    mcp_port = runtime.adcp_sales_port if not is_production else None

    return render_template(
        "index.html",
        tenants=tenant_list,
        mcp_port=mcp_port,
        is_production=is_production,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        total_tenants=total_tenants,
        config_filter=config_filter,
        activity_filter=activity_filter,
    )


def _ad_servers_and_setup(tenants: Sequence[Tenant]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Each listed tenant's ad server, configured or not, or its refusal; and the setup status of those with one.

    The refusal is that tenant's alone (``for_each_seller``): its row shows it, and the others
    still render. The bulk checklist covers the tenants whose ad server resolved.
    """
    from src.core.adapter_factory import for_each_seller
    from src.core.exceptions import AdCPConfigurationError
    from src.services.setup_checklist_service import SetupChecklistService

    ad_servers = for_each_seller(
        ((t.tenant_id, t.adapter_config) for t in tenants), lambda account: account.settings.is_configured()
    )
    configured = {
        tenant_id: answer for tenant_id, answer in ad_servers.items() if not isinstance(answer, AdCPConfigurationError)
    }
    return ad_servers, SetupChecklistService.get_bulk_setup_status(configured)


@core_bp.route("/")
def index():
    """Main index page - shows landing page or redirects based on mode."""
    from src.core.config_loader import is_single_tenant_mode

    # Check if this is actually an /admin/ request that had its prefix stripped by CustomProxyFix.
    # When request.script_root is "/admin", it means the request came via /admin/ path
    # (e.g., tenant.your-domain.com/admin). In this case, delegate to admin_index().
    if request.script_root == "/admin":
        return admin_index()

    # Single-tenant mode: root URL ALWAYS shows the landing page (public API info)
    # Admin UI is only accessible at /admin/
    if is_single_tenant_mode():
        tenant = single_tenant_admin_tenant()
        if tenant:
            from src.landing.landing_page import generate_tenant_landing_page

            # Convert tenant to dict for landing page generator. The page builds every URL
            # from the stored ``virtual_host``, so no host is read off this request.
            tenant_dict = {
                "tenant_id": tenant.tenant_id,
                "name": tenant.name,
                "subdomain": tenant.subdomain,
                "virtual_host": tenant.virtual_host,
            }
            html_content = generate_tenant_landing_page(tenant_dict)
            return Response(html_content, mimetype="text/html")
        # No tenant to show yet: sign in, where a super admin can create one
        return redirect(url_for("auth.login"))

    # Multi-tenant mode below - behavior depends on authentication
    if "user" not in session:
        # Multi-tenant mode - use centralized routing logic
        from src.core.domain_routing import route_landing_page

        result = route_landing_page(dict(request.headers))

        logger.info(
            f"[LANDING DEBUG] Routing decision: type={result.type}, host={result.effective_host}, "
            f"tenant={'yes' if result.tenant else 'no'}"
        )

        # Admin domain should go to login
        if result.type == "admin":
            logger.info("[LANDING DEBUG] Admin domain detected, redirecting to login")
            return redirect(url_for("auth.login"))

        # Custom domain or subdomain with tenant - show agent landing page
        if result.type in ("custom_domain", "subdomain") and result.tenant:
            logger.info(f"[LANDING DEBUG] Tenant found ({result.type}), showing agent landing page")
            from src.landing.landing_page import generate_tenant_landing_page

            # The condition above ensures tenant is not None
            assert result.tenant is not None, "Tenant must be present for custom_domain/subdomain routing"
            html_content = generate_tenant_landing_page(result.tenant)
            return Response(html_content, mimetype="text/html")

        # No tenant found - show signup landing
        logger.info("[LANDING DEBUG] No tenant found, redirecting to signup")
        return redirect(url_for("public.landing"))

    # Check if we're on a tenant-specific subdomain
    tenant = get_tenant_from_hostname()
    if tenant:
        # Redirect to tenant dashboard with tenant_id
        return redirect(url_for("tenants.dashboard", tenant_id=tenant.tenant_id))

    # Check if user is super admin (multi-tenant only). Asked of is_super_admin, which
    # rechecks a cached answer, and never read off the role the sign-in stored.
    if is_super_admin(session_caller_email()):
        # Super admin - show all active tenants with configuration and activity status
        return render_super_admin_index()

    elif session.get("role") in ["tenant_admin", "tenant_user"]:
        # Tenant admin/user - redirect to their tenant dashboard
        tenant_id = session.get("tenant_id")
        if tenant_id:
            return redirect(url_for("tenants.dashboard", tenant_id=tenant_id))
        else:
            return "No tenant associated with your account", 403

    else:
        # Unknown role
        return "Access denied", 403


@core_bp.route("/admin/")
@core_bp.route("/admin")
def admin_index():
    """Admin UI entry point - requires authentication."""
    from src.core.config_loader import is_single_tenant_mode

    logger.debug("admin_index hit, session_keys=%s, has_user=%s", list(session.keys()), "user" in session)

    # Single-tenant mode: redirect to the deployment's tenant dashboard (the
    # @require_tenant_access decorator handles the auth redirect). With no tenant to name --
    # an empty database, or several tenants and a host naming none -- fall through to the
    # multi-tenant path: sign in, then a super admin sees the tenant list and can create one.
    if is_single_tenant_mode():
        tenant = single_tenant_admin_tenant()
        if tenant is not None:
            return redirect(url_for("tenants.dashboard", tenant_id=tenant.tenant_id))

    # Multi-tenant mode: check authentication
    if "user" not in session:
        # If on a tenant subdomain, redirect to tenant-specific login
        # This ensures tenant OIDC config is checked before global OAuth
        tenant = get_tenant_from_hostname()
        if tenant:
            return redirect(url_for("auth.tenant_login", tenant_id=tenant.tenant_id))
        return redirect(url_for("auth.login"))

    # Multi-tenant mode: check for tenant context or show tenant selector
    if is_super_admin(session_caller_email()):
        # Super admin - delegate directly to index() handler instead of redirecting
        # Redirecting to core.index would create an infinite loop because index()
        # delegates back to admin_index() when script_root == "/admin"
        return render_super_admin_index()

    # Regular user - check for tenant context
    tenant_id = session.get("tenant_id")
    if tenant_id:
        return redirect(url_for("tenants.dashboard", tenant_id=tenant_id))

    # No tenant context - show tenant selector
    return redirect(url_for("auth.select_tenant"))


@core_bp.route("/health")
def health():
    """Health check endpoint: a fixed answer, and a log line without a traceback when the database is down."""
    healthy, _ = check_database_health(force=True)
    if not healthy:
        return "Database connection failed", 500
    return "OK", 200


@core_bp.route("/health/config")
def health_config():
    """Configuration health check endpoint."""
    from src.core.startup import configuration_health

    body, status = configuration_health("admin-ui")
    return jsonify(body), status


@core_bp.route("/metrics")
def metrics():
    """Prometheus metrics endpoint."""
    from src.core.metrics import get_metrics_text

    return get_metrics_text(), 200, {"Content-Type": "text/plain; charset=utf-8"}


def _tenant_already_exists(db_session, tenant_id: str, subdomain: str):
    """The create-tenant page's answer when either tenants index is taken, else None.

    Both keys have to be checked, not just ``tenant_id``: this route derives
    ``tenant_id`` from the submitted subdomain, but the tenant management API mints
    a uuid-derived one, so a tenant created there holding this subdomain leaves a
    tenant_id-only check clean and the INSERT trips ``tenants_subdomain_key``
    instead. ``resolve_or_write`` names both indexes, and it re-invokes this on the
    race path — so anything it narrows on has to be visible here, or the re-resolve
    finds nothing and re-raises.
    """
    if TenantLookupRepository(db_session).find_by_id_or_subdomain(tenant_id, subdomain):
        flash(f"Tenant with ID {tenant_id} already exists", "error")
        return render_template("create_tenant.html")
    return None


def _missing_required_tenant_field(tenant_name: str, virtual_host: str) -> str | None:
    """The first field this form cannot create a tenant without, or None.

    ``virtual_host`` is among them because the operator running this form is the only
    party who knows where the deployment answers for the tenant, and nothing derives one
    on their behalf. A tenant created without it was reachable by no ``Host`` at all and
    published ``http://localhost:8080`` as its public A2A endpoint.
    """
    if not tenant_name:
        return "Tenant name is required"
    if not virtual_host:
        return "Virtual host is required — it is the address this tenant is served at"
    return None


@core_bp.route("/create_tenant", methods=["GET"])
@require_auth(admin_only=True)
def create_tenant_form():
    """Show the create tenant form."""
    return render_template("create_tenant.html")


@core_bp.route("/create_tenant", methods=["POST"])
@require_auth(admin_only=True)
@log_admin_action("create_tenant")
def create_tenant():
    """Create a new tenant."""
    tenant_name = request.form.get("name", "").strip()
    subdomain = request.form.get("subdomain", "").strip()
    virtual_host = request.form.get("virtual_host", "").strip()
    ad_server = request.form.get("ad_server", "").strip() or None  # Default to None, not mock

    if refusal := _missing_required_tenant_field(tenant_name, virtual_host):
        flash(refusal, "error")
        return render_template("create_tenant.html")

    # Generate tenant ID if not provided
    if not subdomain:
        subdomain = tenant_name.lower().replace(" ", "_").replace("-", "_")
        # Remove non-alphanumeric characters
        subdomain = "".join(c for c in subdomain if c.isalnum() or c == "_")

    tenant_id = f"tenant_{subdomain}"

    with get_db_session() as db_session:
        # Create new tenant
        # Authorization is input to the shared builder; the model validates domains.
        authorized_emails = request.form.get("authorized_emails", "")
        email_list = [email.strip() for email in authorized_emails.split(",") if email.strip()]
        creator_email = session.get("user")
        if creator_email and creator_email not in email_list:
            email_list.append(creator_email)
        domains = [domain.strip() for domain in request.form.get("authorized_domains", "").split(",") if domain.strip()]

        tenant_setup = TenantSetup(
            tenant_id=tenant_id,
            name=tenant_name,
            subdomain=subdomain,
            virtual_host=virtual_host,
            is_active=True,
            measurement_providers={"providers": ["Publisher Ad Server"], "default": "Publisher Ad Server"},
            adapter=ad_server,
            # GAM's network and token go into its settings, the record the adapter factory
            # reads (#2523). An empty field is no value: None, never "".
            adapter_settings=_posted_gam_settings() if ad_server == gam.ID else None,
            authorized_emails=email_list or None,
            authorized_domains=domains,
            auto_approve_format_ids=None,
            enable_axe_signals="enable_axe_signals" in request.form,
            human_review_required="human_review_required" in request.form,
        )
        # A tenant that chose no ad server has no adapter_config record and configures one in
        # its settings.
        new_tenant = build_tenant(tenant_setup, now=datetime.now(UTC))

        # Set feature flags
        new_tenant.max_daily_budget = float(request.form.get("max_daily_budget", "10000"))

        conflict = resolve_or_write(
            db_session,
            conflict=lambda: _tenant_already_exists(db_session, tenant_id, subdomain),
            write=lambda: db_session.add(new_tenant),
            constraint=("tenants_pkey", "tenants_subdomain_key"),
        )
        if conflict is not None:
            return conflict
        db_session.commit()

        # Note: No default principal created - principals must be added manually
        # to map to real advertiser accounts in the ad server (GAM, Kevel, etc.)

        flash(f"Tenant '{tenant_name}' created successfully!", "success")
        return redirect(url_for("tenants.dashboard", tenant_id=tenant_id))


@core_bp.route("/admin/tenant/<tenant_id>/reactivate", methods=["POST"])
@require_auth(admin_only=True)
@log_admin_action("reactivate_tenant")
def reactivate_tenant(tenant_id):
    """Reactivate a deactivated tenant (super admin only, which ``require_auth(admin_only=True)`` checks)."""
    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()

        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Already active?
        if tenant.is_active:
            flash(f"Tenant '{tenant.name}' is already active", "warning")
            return redirect(url_for("core.index"))

        # Reactivate tenant
        tenant.is_active = True
        tenant.updated_at = datetime.now(UTC)
        db_session.commit()

        logger.info(f"Tenant {tenant_id} ({tenant.name}) reactivated by super admin {session.get('user', 'unknown')}")

        flash(f"Sales agent '{tenant.name}' has been reactivated successfully", "success")
        return redirect(url_for("core.index"))


def _posted_gam_settings() -> gam.Settings:
    """GAM's settings from the create-tenant form: its network code and OAuth refresh token."""
    refresh_token = request.form.get("gam_refresh_token", "").strip()
    return gam.Settings(
        network_code=request.form.get("gam_network_code") or None,
        auth=OAuth.for_token(refresh_token) if refresh_token else None,
    )
