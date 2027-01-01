"""Tenant management blueprint for admin UI.

⚠️ ROUTING NOTICE: This file contains the ACTUAL handler for tenant settings!
- URL: /admin/tenant/{id}/settings
- Function: settings()
- DO NOT confuse with src/admin/blueprints/settings.py which handles superadmin settings
"""

import json
import logging
import os
from datetime import UTC, datetime

from babel import numbers as babel_numbers
from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import func, select

from src.admin.form_validation import sanitize_form_data, validate_form_data
from src.admin.services import DashboardService
from src.admin.utils import get_tenant_config_from_db, require_tenant_access
from src.admin.utils.audit_decorator import log_admin_action
from src.core.config import get_settings
from src.core.config_loader import is_single_tenant_mode
from src.core.database.database_session import get_db_session
from src.core.database.models import Tenant, UserRole
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.sync_job import SyncJobRepository
from src.core.database.repositories.uow import TenantConfigUoW
from src.core.operator_errors import ConnectionTestFailed, StateConflict, best_effort_call
from src.core.schemas.ai_review_policy import MAX_CONFIDENCE_THRESHOLD, MIN_CONFIDENCE_THRESHOLD
from src.services.ai.factory import tenant_ai_enabled
from src.services.setup_checklist_service import SetupChecklistService
from src.services.slack_notifier import SlackNotifier
from src.services.sync_jobs import inventory_sync_in_progress

logger = logging.getLogger(__name__)

# Create Blueprint
tenants_bp = Blueprint("tenants", __name__, url_prefix="/tenant")


def get_available_currencies():
    """Get list of all ISO 4217 currency codes with names from Babel.

    Returns:
        list: List of dicts with 'code' and 'name' keys, sorted by code
        Example: [{'code': 'USD', 'name': 'US Dollar'}, ...]
    """
    currencies = []
    # Get all currency codes from Babel's currency data
    from babel.core import get_global

    currency_data = get_global("currency_names")
    for code in sorted(currency_data.keys()):
        name = babel_numbers.get_currency_name(code, locale="en")
        if name:  # Skip if no English name available
            currencies.append({"code": code, "name": name})

    return currencies


def _setup_status_tile(tenant_id: str) -> dict | None:
    """The setup checklist widget's data, or None so the page still renders when it cannot be built."""
    return best_effort_call("Failed to load setup checklist", SetupChecklistService(tenant_id).get_setup_status)


@tenants_bp.route("/<tenant_id>")
@require_tenant_access()
def dashboard(tenant_id):
    """Show tenant dashboard using single data source pattern."""
    # Use DashboardService for all dashboard data (SINGLE DATA SOURCE PATTERN)
    dashboard_service = DashboardService(tenant_id)
    tenant = dashboard_service.get_tenant()

    if not tenant:
        flash("Tenant not found", "error")
        return redirect(url_for("core.index"))

    # Get all metrics from centralized service
    metrics = dashboard_service.get_dashboard_metrics()

    # Get recent media buys
    recent_buys = dashboard_service.get_recent_media_buys(limit=10)

    # Get chart data
    chart_data_dict = dashboard_service.get_chart_data()

    # Get tenant config for features
    config = get_tenant_config_from_db(tenant_id)
    features = config.get("features", {})

    # Get setup checklist status
    # Show widget always (users can access recommended tasks even after critical complete)
    setup_status = _setup_status_tile(tenant_id)

    return render_template(
        "tenant_dashboard.html",
        tenant=tenant,
        tenant_id=tenant_id,
        # Legacy template variables (calculated by service)
        active_campaigns=metrics["live_buys"],
        total_spend=metrics["total_revenue"],
        principals_count=metrics["total_advertisers"],
        products_count=metrics["products_count"],
        recent_buys=recent_buys,
        recent_media_buys=recent_buys,  # Same data, different name for template
        features=features,
        # Chart data
        revenue_data=json.dumps(metrics["revenue_data"]),
        chart_labels=chart_data_dict["labels"],
        chart_data=chart_data_dict["data"],
        # Metrics object (single source of truth)
        metrics=metrics,
        # Setup checklist
        setup_status=setup_status,
        reporting_available=dashboard_service.uses_gam(),
    )


@tenants_bp.route("/<tenant_id>/setup-checklist")
@require_tenant_access()
def setup_checklist(tenant_id):
    """Show full setup checklist page."""
    with get_db_session() as session:
        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = session.scalars(stmt).first()

        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Get setup status
        checklist_service = SetupChecklistService(tenant_id)
        setup_status = checklist_service.get_setup_status()

        return render_template("setup_checklist.html", tenant=tenant, tenant_id=tenant_id, setup_status=setup_status)


@tenants_bp.route("/<tenant_id>/settings")
@tenants_bp.route("/<tenant_id>/settings/<section>")
@require_tenant_access()
def tenant_settings(tenant_id, section=None):
    """Show tenant settings page.

    ⚠️ IMPORTANT: This is the ACTUAL handler for /admin/tenant/{id}/settings URLs.
    Function renamed from settings() to tenant_settings() for clarity.

    This function handles the main tenant settings UI including:
    - Adapter selection and configuration
    - GAM OAuth status
    - Template rendering with active_adapter variable
    """
    with get_db_session() as db_session:
        from sqlalchemy import select

        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(stmt).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Get adapter config
        adapter_config_obj = tenant.adapter_config

        # Get active adapter - this was missing!
        active_adapter = None
        if tenant.ad_server:
            active_adapter = tenant.ad_server
        elif adapter_config_obj and adapter_config_obj.adapter_type:
            active_adapter = adapter_config_obj.adapter_type

        # Get OAuth status for GAM
        oauth_configured = False
        if adapter_config_obj and adapter_config_obj.adapter_type == "google_ad_manager":
            oauth_configured = bool(adapter_config_obj._gam_refresh_token)

        # Check if GAM OAuth credentials are configured
        gam_oauth_configured = get_settings().auth.gam_oauth_configured

        # Get advertiser data for the advertisers section
        from src.core.database.models import GAMInventory

        principals = PrincipalRepository(db_session, tenant_id).list_all()
        advertiser_count = len(principals)
        active_advertisers = len(principals)  # For now, assume all are active

        # The inventory sync in progress, as a start decides it (inventory_sync_in_progress): a job
        # a stopped process left running does not count, so the page offers a sync, and that
        # start fails the job.
        running_sync = None
        if active_adapter == "google_ad_manager":
            running_sync = inventory_sync_in_progress(SyncJobRepository(db_session, tenant_id))

        # Get last sync time from most recently updated inventory item
        last_sync_time = None
        print(f"DEBUG: Checking last sync time - active_adapter: {active_adapter}")
        if active_adapter == "google_ad_manager":
            stmt = (
                select(GAMInventory.updated_at)
                .filter_by(tenant_id=tenant_id)
                .order_by(GAMInventory.updated_at.desc())
                .limit(1)
            )
            last_updated = db_session.scalar(stmt)
            print(f"DEBUG: Last inventory update for tenant {tenant_id}: {last_updated}")
            if last_updated:
                from datetime import datetime

                # Format as human-readable time
                now = datetime.now(UTC)
                diff = now - last_updated.replace(tzinfo=UTC)
                if diff.total_seconds() < 60:
                    last_sync_time = "Just now"
                elif diff.total_seconds() < 3600:
                    mins = int(diff.total_seconds() / 60)
                    last_sync_time = f"{mins} minute{'s' if mins != 1 else ''} ago"
                elif diff.total_seconds() < 86400:
                    hours = int(diff.total_seconds() / 3600)
                    last_sync_time = f"{hours} hour{'s' if hours != 1 else ''} ago"
                else:
                    last_sync_time = last_updated.strftime("%b %d, %Y at %I:%M %p")

        # Convert adapter_config to dict format for template compatibility
        adapter_config_dict = {}
        if adapter_config_obj:
            adapter_config_dict = {
                "network_code": adapter_config_obj.gam_network_code or "",
                # Whether one is stored, never the token: the page must not be able to render it
                "refresh_token": bool(adapter_config_obj._gam_refresh_token),
                "trafficker_id": adapter_config_obj.gam_trafficker_id or "",
                "application_name": getattr(adapter_config_obj, "gam_application_name", "") or "",
                "service_account_email": adapter_config_obj.gam_service_account_email or "",
                "network_currency": adapter_config_obj.gam_network_currency or "",
                "secondary_currencies": adapter_config_obj.gam_secondary_currencies or [],
                "network_timezone": adapter_config_obj.gam_network_timezone or "",
            }

        # Get environment info for URL generation
        runtime = get_settings().runtime
        is_production = runtime.is_production
        mcp_port = runtime.adcp_sales_port if not is_production else None

        # JSON fields are automatically deserialized by JSONType
        # These are now guaranteed to be lists (or None) from the database
        authorized_domains = tenant.authorized_domains or []
        authorized_emails = tenant.authorized_emails or []

        # Get product counts
        from src.core.database.models import Product

        stmt = select(Product).filter_by(tenant_id=tenant_id)
        products = db_session.scalars(stmt).all()
        product_count = len(products)
        # Note: Product model doesn't have status field
        active_products = product_count  # All products are considered active
        draft_products = 0  # No draft status tracking

        # No creative-format count: formats are fetched from creative agents over AdCP,
        # not stored in this database, so the template has no section to fill.

        # Get inventory counts
        from src.core.database.models import GAMInventory

        stmt = select(func.count()).select_from(GAMInventory).filter_by(tenant_id=tenant_id)
        inventory_count = db_session.scalar(stmt) or 0

        stmt = select(func.count()).select_from(GAMInventory).filter_by(tenant_id=tenant_id, inventory_type="ad_unit")
        ad_units_count = db_session.scalar(stmt) or 0

        stmt = select(func.count()).select_from(GAMInventory).filter_by(tenant_id=tenant_id, inventory_type="placement")
        placements_count = db_session.scalar(stmt) or 0

        stmt = (
            select(func.count())
            .select_from(GAMInventory)
            .filter_by(tenant_id=tenant_id, inventory_type="custom_targeting_key")
        )
        custom_targeting_keys_count = db_session.scalar(stmt) or 0

        stmt = (
            select(func.count())
            .select_from(GAMInventory)
            .filter_by(tenant_id=tenant_id, inventory_type="custom_targeting_value")
        )
        custom_targeting_values_count = db_session.scalar(stmt) or 0

        # All services (MCP, A2A, Admin) run on the same unified port
        admin_port = runtime.adcp_sales_port if not is_production else None
        a2a_port = admin_port

        # Get currency limits for this tenant
        from src.core.database.models import CurrencyLimit

        stmt = select(CurrencyLimit).filter_by(tenant_id=tenant_id).order_by(CurrencyLimit.currency_code)
        currency_limits = db_session.scalars(stmt).all()

        # Whether ranking and review can run for this seller, with the platform's credential
        # as fallback (src/services/ai/factory.py). The Policy page asks the same of policy checks.
        ai_enabled = tenant_ai_enabled(tenant)

        # Get AI configuration for template
        ai_config = tenant.ai_config or {}
        current_provider = ai_config.get("provider", "")
        current_model = ai_config.get("model", "")

        # Get setup checklist status
        setup_status = _setup_status_tile(tenant_id)

        script_name = request.script_root or request.environ.get("SCRIPT_NAME", "")

        # Get available currencies from Babel
        available_currencies = get_available_currencies()

        return render_template(
            "tenant_settings.html",
            tenant=tenant,
            ai_review_policy=tenant.ai_review_policy,
            confidence_threshold_min=MIN_CONFIDENCE_THRESHOLD,
            confidence_threshold_max=MAX_CONFIDENCE_THRESHOLD,
            ai_enabled=ai_enabled,
            current_provider=current_provider,
            current_model=current_model,
            tenant_id=tenant_id,
            section=section or "general",
            active_adapter=active_adapter,
            adapter_config=adapter_config_dict,  # Use dict format
            oauth_configured=oauth_configured,
            gam_oauth_configured=gam_oauth_configured,  # Environment check for GAM OAuth
            last_sync_time=last_sync_time,
            running_sync=running_sync,  # Pass running sync info
            principals=principals,
            advertiser_count=advertiser_count,
            active_advertisers=active_advertisers,
            mcp_port=mcp_port,
            a2a_port=a2a_port,
            admin_port=admin_port,
            is_production=is_production,
            script_name=script_name,
            favicon_extensions=sorted(ALLOWED_FAVICON_EXTENSIONS),
            authorized_domains=authorized_domains,
            authorized_emails=authorized_emails,
            product_count=product_count,
            active_products=active_products,
            draft_products=draft_products,
            inventory_count=inventory_count,
            ad_units_count=ad_units_count,
            currency_limits=currency_limits,
            placements_count=placements_count,
            custom_targeting_keys_count=custom_targeting_keys_count,
            custom_targeting_values_count=custom_targeting_values_count,
            setup_status=setup_status,
            available_currencies=available_currencies,  # Currency list from Babel
            single_tenant_mode=is_single_tenant_mode(),
        )


@tenants_bp.route("/<tenant_id>/update", methods=["POST"])
@log_admin_action("update")
@require_tenant_access(role=UserRole.ADMIN)
def update(tenant_id):
    """Update tenant settings."""
    settings_url = url_for("tenants.tenant_settings", tenant_id=tenant_id)
    # Sanitize form data
    form_data = sanitize_form_data(request.form.to_dict())

    # Validate form data
    is_valid, errors = validate_form_data(form_data, ["name", "subdomain"])
    if not is_valid:
        for error in errors:
            flash(error, "error")
        return redirect(settings_url)

    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Update tenant
        tenant.name = form_data.get("name", tenant.name)
        tenant.subdomain = form_data.get("subdomain", tenant.subdomain)
        tenant.billing_plan = form_data.get("billing_plan", tenant.billing_plan)
        tenant.updated_at = datetime.now(UTC)

        db_session.commit()
        flash("Tenant settings updated successfully", "success")

    return redirect(settings_url)


class SlackWebhookNotConfigured(StateConflict):
    """The tenant has no Slack webhook stored, so there is nothing to send a test message to."""

    MESSAGE = "No Slack webhook configured"


@tenants_bp.route("/<tenant_id>/test_slack", methods=["POST"])
@log_admin_action("test_slack")
@require_tenant_access()
def test_slack(tenant_id):
    """Test Slack webhook."""
    # The message is sent after the read's transaction ends: a rollback cannot undo it.
    with TenantConfigUoW(tenant_id) as uow:
        assert uow.tenant_config is not None
        tenant = uow.tenant_config.require(uow.tenant_config.get_tenant)
        webhook_url, tenant_name = tenant.slack_webhook_url, tenant.name

    if not webhook_url:
        raise SlackWebhookNotConfigured(f"Slack test for tenant {tenant_id}: no webhook stored")

    # One Block Kit owner: the route does not assemble its own blocks or dial the
    # egress seam itself, because that duplicates slack_notifier and skips its
    # retry/record bookkeeping.
    #
    # max_retries=1 is deliberate: a test notification that silently sends three
    # times is worse than one that fails visibly.
    sent = SlackNotifier(webhook_url=webhook_url).send_message(
        text=f"🎉 Test message from Prebid Sales Agent for {tenant_name}",
        blocks=[
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Test Notification*\nThis is a test message from the Prebid Sales Agent for *{tenant_name}*."
                    ),
                },
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Sent at {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}",
                    }
                ],
            },
        ],
        tenant_id=tenant_id,
        max_retries=1,
    )

    if not sent:
        # Fixed text: Slack's own response body is a counterparty response and is
        # never echoed back to the operator.
        raise ConnectionTestFailed(
            f"Slack test for tenant {tenant_id}: delivery failed", details=("Slack webhook delivery failed",)
        )

    return jsonify({"success": True, "message": "Test message sent successfully"})


@tenants_bp.route("/<tenant_id>/deactivate", methods=["POST"])
@log_admin_action("deactivate_tenant")
@require_tenant_access(role=UserRole.ADMIN)
def deactivate_tenant(tenant_id):
    """Deactivate (soft delete) a tenant."""
    # Get confirmation from form
    confirm_name = request.form.get("confirm_name", "").strip()

    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()

        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Verify name matches
        if confirm_name != tenant.name:
            flash("Confirmation name did not match. Deactivation cancelled.", "error")
            return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="danger-zone"))

        # Already inactive?
        if not tenant.is_active:
            flash("This sales agent is already deactivated.", "warning")
            return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="danger-zone"))

        # Deactivate tenant (soft delete)
        tenant.is_active = False
        tenant.updated_at = datetime.now(UTC)
        db_session.commit()

        # Log to application logs
        logger.info(f"Tenant {tenant_id} ({tenant.name}) deactivated by user {session.get('user', 'unknown')}")

        # The audit row is written by @log_admin_action("deactivate_tenant").

        # Clear session and redirect to login
        session.clear()
        flash(
            f"Sales agent '{tenant.name}' has been deactivated. All data is preserved. Contact support to reactivate.",
            "success",
        )
        return redirect(url_for("auth.login", logged_out=1))


@tenants_bp.route("/<tenant_id>/media-buys", methods=["GET"])
@require_tenant_access()
def media_buys_list(tenant_id):
    """List media buys with optional status filter."""
    from src.admin.services.media_buy_readiness_service import MediaBuyReadinessService
    from src.core.database.models import Product
    from src.core.database.repositories import MediaBuyRepository

    # Get status filter from query params
    status_filter = request.args.get("status")

    with get_db_session() as db_session:
        # Get tenant
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Get all media buys
        repo = MediaBuyRepository(db_session, tenant_id)
        all_media_buys = repo.list_all_ordered_by_created()

        # Calculate readiness state for each and filter
        media_buys_with_state = []
        for media_buy in all_media_buys:
            readiness = MediaBuyReadinessService.get_readiness_state(
                media_buy.media_buy_id, tenant_id, session=db_session
            )

            # Apply status filter if specified
            if status_filter and readiness["state"] != status_filter:
                continue

            # Get principal name
            principal = None
            if media_buy.principal_id:
                principal = PrincipalRepository(db_session, tenant_id).get(media_buy.principal_id)

            # Get product names from packages
            product_names = []
            if media_buy.raw_request and "packages" in media_buy.raw_request:
                for package in media_buy.raw_request["packages"]:
                    product_id = package.get("product_id")
                    if product_id:
                        stmt = select(Product).filter_by(tenant_id=tenant_id, product_id=product_id)
                        product = db_session.scalars(stmt).first()
                        if product:
                            product_names.append(product.name)

            media_buys_with_state.append(
                {
                    "media_buy": media_buy,
                    "readiness_state": readiness["state"],
                    "is_ready": readiness["is_ready_to_activate"],
                    "principal_name": principal.name if principal else "Unknown",
                    "product_names": product_names,
                    "packages_ready": readiness["packages_with_creatives"],
                    "packages_total": readiness["packages_total"],
                    "blocking_issues": readiness.get("blocking_issues", []),
                }
            )

        return render_template(
            "media_buys_list.html",
            tenant=tenant,
            tenant_id=tenant_id,
            media_buys=media_buys_with_state,
            status_filter=status_filter,
        )


@tenants_bp.route("/<tenant_id>/settings/auth")
@require_tenant_access()
def auth_settings(tenant_id):
    """Redirect to users page for authentication management."""
    # SSO config moved to users page
    return redirect(url_for("users.list_users", tenant_id=tenant_id))


#: The favicon formats an upload accepts, each with the leading bytes it starts with (the
#: extension alone proves nothing). Raster formats only: an SVG is a document that can carry
#: script, and an uploaded favicon is served from the admin origin.
_FAVICON_SIGNATURES = {
    "ico": b"\x00\x00\x01\x00",
    "png": b"\x89PNG\r\n\x1a\n",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
}
ALLOWED_FAVICON_EXTENSIONS = frozenset(_FAVICON_SIGNATURES)
#: What an upload may have left on disk: the allowed formats, and an SVG from before SVG was refused.
_STORED_FAVICON_EXTENSIONS = ALLOWED_FAVICON_EXTENSIONS | {"svg"}
MAX_FAVICON_SIZE = 1 * 1024 * 1024  # 1MB


def _favicon_content_matches(ext: str, head: bytes) -> bool:
    """Whether a file's first bytes are those of the image format its extension names."""
    signature = _FAVICON_SIGNATURES.get(ext)
    return signature is not None and head.startswith(signature)


def _remove_stored_favicons(tenant_favicon_dir: str) -> None:
    """Delete every favicon file an upload may have left in *tenant_favicon_dir*."""
    for ext in _STORED_FAVICON_EXTENSIONS:
        path = os.path.join(tenant_favicon_dir, f"favicon.{ext}")
        if os.path.exists(path):
            os.remove(path)


def _get_favicon_upload_dir() -> str:
    """Get the favicon upload directory path."""
    # Get the project root (where static/ lives)
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(current_dir)))
    return os.path.join(project_root, "static", "favicons")


def _allowed_favicon_file(filename: str) -> bool:
    """Check if the file extension is allowed for favicons."""
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_FAVICON_EXTENSIONS


def _tenant_favicon_dir(base_dir: str, tenant_id: str) -> str | None:
    """Return the resolved favicon directory for *tenant_id*, or None if it escapes *base_dir*."""
    resolved_base = os.path.realpath(base_dir)
    resolved_tenant = os.path.realpath(os.path.join(base_dir, tenant_id))
    if resolved_tenant.startswith(resolved_base + os.sep):
        return resolved_tenant
    return None


def _is_valid_favicon_url(url: str) -> bool:
    """Validate that a favicon URL is safe (HTTP/HTTPS only, no javascript: etc.)."""
    if not url:
        return True  # Empty URL is valid (clears the favicon)
    url_lower = url.lower()
    # Only allow HTTP and HTTPS URLs
    if not (url_lower.startswith("http://") or url_lower.startswith("https://")):
        return False
    # Block javascript: and data: schemes that could be obfuscated
    if "javascript:" in url_lower or "data:" in url_lower:
        return False
    return True


@tenants_bp.route("/<tenant_id>/upload_favicon", methods=["POST"])
@log_admin_action("upload_favicon")
@require_tenant_access()
def upload_favicon(tenant_id):
    """Upload a custom favicon for the tenant."""
    if "favicon" not in request.files:
        flash("No file selected", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    file = request.files["favicon"]
    if file.filename == "":
        flash("No file selected", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    if not file.filename or not _allowed_favicon_file(file.filename):
        flash(f"Invalid file type. Allowed: {', '.join(ALLOWED_FAVICON_EXTENSIONS)}", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    # Check file size
    file.seek(0, 2)  # Seek to end
    file_size = file.tell()
    file.seek(0)  # Reset to beginning

    if file_size > MAX_FAVICON_SIZE:
        flash(f"File too large. Maximum size: {MAX_FAVICON_SIZE // 1024}KB", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    ext = file.filename.rsplit(".", 1)[1].lower()
    head = file.read(8)
    file.seek(0)
    if not _favicon_content_matches(ext, head):
        flash("The file is not a valid ICO, PNG or JPEG image", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    # Create tenant-specific favicon directory
    upload_dir = _get_favicon_upload_dir()
    tenant_favicon_dir = _tenant_favicon_dir(upload_dir, tenant_id)
    if tenant_favicon_dir is None:
        logger.error(f"Path traversal attempt detected for tenant: {tenant_id}")
        flash("Invalid tenant ID", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))
    os.makedirs(tenant_favicon_dir, exist_ok=True)

    # Save as favicon.{ext} in the tenant's directory
    filename = f"favicon.{ext}"
    filepath = os.path.join(tenant_favicon_dir, filename)

    _remove_stored_favicons(tenant_favicon_dir)

    # Save the new favicon
    file.save(filepath)

    # Update the tenant's favicon_url in the database
    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if tenant:
            # Store as a relative URL path
            tenant.favicon_url = f"/static/favicons/{tenant_id}/{filename}"
            tenant.updated_at = datetime.now(UTC)
            db_session.commit()

    flash("Favicon uploaded successfully", "success")

    return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))


@tenants_bp.route("/<tenant_id>/update_favicon_url", methods=["POST"])
@log_admin_action("update_favicon_url")
@require_tenant_access()
def update_favicon_url(tenant_id):
    """Update the tenant's favicon URL (for external URLs)."""
    form_data = sanitize_form_data(request.form.to_dict())
    favicon_url = form_data.get("favicon_url", "").strip()

    # Validate URL is safe (HTTP/HTTPS only)
    if favicon_url and not _is_valid_favicon_url(favicon_url):
        flash("Invalid favicon URL. Only HTTP and HTTPS URLs are allowed.", "error")
        return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))

    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # Clear or update the favicon URL
        tenant.favicon_url = favicon_url if favicon_url else None
        tenant.updated_at = datetime.now(UTC)
        db_session.commit()

        if favicon_url:
            flash("Favicon URL updated successfully", "success")
        else:
            flash("Favicon URL cleared - using default favicon", "success")

    return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))


@tenants_bp.route("/<tenant_id>/remove_favicon", methods=["POST"])
@log_admin_action("remove_favicon")
@require_tenant_access()
def remove_favicon(tenant_id):
    """Remove the tenant's custom favicon."""
    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("core.index"))

        # If it's an uploaded file, try to delete it
        if tenant.favicon_url and tenant.favicon_url.startswith("/static/favicons/"):
            upload_dir = _get_favicon_upload_dir()
            tenant_favicon_dir = _tenant_favicon_dir(upload_dir, tenant_id)
            if tenant_favicon_dir is not None:
                _remove_stored_favicons(tenant_favicon_dir)
            else:
                logger.error(f"Path traversal attempt detected for tenant: {tenant_id}")

        # Clear the favicon URL
        tenant.favicon_url = None
        tenant.updated_at = datetime.now(UTC)
        db_session.commit()

    flash("Favicon removed - using default favicon", "success")

    return redirect(url_for("tenants.tenant_settings", tenant_id=tenant_id, section="account"))
