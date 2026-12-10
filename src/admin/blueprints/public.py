"""Public routes blueprint for self-service tenant signup."""

import logging
from datetime import UTC, datetime
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import select

from src.admin.blueprints.core import get_tenant_from_hostname
from src.admin.utils import tenant_access_refusal
from src.admin.utils.helpers import clear_session_identity, session_is_tenant_scoped
from src.core.config import get_settings
from src.core.database.database_session import get_db_session
from src.core.database.integrity import resolve_or_write
from src.core.database.models import Tenant, User
from src.core.database.repositories import TenantLookupRepository
from src.core.database.repositories.principal import PrincipalRepository
from src.core.helpers.adapter_helpers import tenant_connection
from src.services.tenant_provisioning import (
    CurrencyLimitSetup,
    TenantSetup,
    build_admin_user,
    build_connection,
    build_currency_limits,
    build_tenant,
)

logger = logging.getLogger(__name__)

# Create blueprint (no authentication required)
public_bp = Blueprint("public", __name__)


@public_bp.route("/signup")
def landing():
    """Public landing page for self-service signup."""
    # Signup belongs at the main site, so a host that BELONGS to a tenant goes to that
    # tenant's login instead. Which tenant a host names is the admin plane's one lookup,
    # asked here rather than re-derived.
    if get_tenant_from_hostname():
        flash("Signup is only available at the main site.", "info")
        return redirect(url_for("auth.login"))

    # If user is already authenticated, redirect to their dashboard
    if "user" in session:
        # Check if they already have a tenant
        if session.get("tenant_id"):
            return redirect(url_for("tenants.dashboard", tenant_id=session["tenant_id"]))
        # Super admin - redirect to main index
        if session.get("is_super_admin"):
            return redirect(url_for("core.index"))

    return render_template("landing.html")


def _signup_identity_refusal() -> str | None:
    """Why the signed-in caller cannot sign up a tenant, or None when they can.

    Signup stores the caller's email as an authorized email and its domain as an
    authorized domain, and makes the caller the new tenant's admin. That email must come
    from the deployment's own sign-in: a tenant's SSO vouches for nothing outside that
    tenant, and its provider can assert any address.
    """
    if session_is_tenant_scoped():
        return "Sign in with the main sign-in, not a tenant's SSO, to create a tenant."
    return None


def _signup_session_refusal(not_signed_in: str):
    """The answer to a signup step whose caller may not sign up, or None when they may.

    Not signed in: back to the sign-in, keeping the signup going. Signed in with an
    identity signup cannot use (:func:`_signup_identity_refusal`): the signup ends.
    """
    if "user" not in session:
        flash(not_signed_in, "error")
        session["signup_flow"] = True  # Maintain signup context
        return redirect(url_for("public.signup_start"))
    if refusal := _signup_identity_refusal():
        flash(refusal, "error")
        session.pop("signup_flow", None)
        session.pop("signup_step", None)
        return redirect(url_for("public.landing"))
    return None


@public_bp.route("/signup/start")
def signup_start():
    """Initiate Google OAuth for signup flow."""
    # Signup signs in afresh through the deployment's sign-in; a tenant SSO identity
    # does not carry into it.
    if session_is_tenant_scoped():
        clear_session_identity()

    # Set signup context in session
    session["signup_flow"] = True
    session["signup_step"] = "oauth"

    # Redirect to Google OAuth
    return redirect(url_for("auth.google_auth"))


@public_bp.route("/signup/onboarding")
def signup_onboarding():
    """Onboarding wizard after Google OAuth (authenticated)."""
    # Verify signup flow is active
    if not session.get("signup_flow"):
        flash("Invalid signup session. Please start again.", "error")
        return redirect(url_for("public.landing"))

    # Verify user is authenticated, with an identity signup can use
    if (refused := _signup_session_refusal("You must sign in with Google to continue.")) is not None:
        return refused

    # Get user info from session
    user_email = session.get("user")
    user_name = session.get("user_name", "")

    return render_template(
        "signup_onboarding.html",
        user_email=user_email,
        user_name=user_name,
    )


def _self_serve_wildcard_domain() -> str | None:
    """The domain a self-serve tenant may be named under, or None when there is none.

    A signing-up publisher cannot know where this deployment answers, so signup is the one
    creation path that DERIVES a host — and it may only do so where the derived name is
    true by construction of the deployment. ``config/nginx/nginx-multi-tenant.conf`` serves
    ``*.${SALES_AGENT_DOMAIN}`` and lets the app pick the tenant from the ``Host``, so those
    two settings TOGETHER are what make ``f"{subdomain}.{domain}"`` a host something
    actually serves.

    On a single-tenant install nginx is ``server_name _`` with no wildcard, and the same
    expression is fiction — which is precisely what #1845 published. So this answers None
    there and the signup is refused rather than a host invented.
    """
    runtime = get_settings().runtime
    if runtime.adcp_multi_tenant and runtime.sales_agent_domain:
        return runtime.sales_agent_domain
    return None


def _signup_refusal(publisher_name: str, wildcard_domain: str | None) -> str | None:
    """Why this signup cannot proceed, or None when it can.

    ``wildcard_domain`` is required for the reason :func:`_self_serve_wildcard_domain`
    gives: without it there is no host this tenant could be named at that the deployment
    actually serves, and signup is the one path that would otherwise derive one.
    """
    if not publisher_name:
        return "Publisher name is required"
    if wildcard_domain is None:
        return (
            "Self-serve signup needs a multi-tenant deployment with SALES_AGENT_DOMAIN "
            "configured. Ask an administrator to create this tenant."
        )
    return None


@public_bp.route("/signup/provision", methods=["POST"])
def provision_tenant():
    """Provision new tenant from signup form."""
    # Verify signup flow is active
    if not session.get("signup_flow"):
        flash("Invalid signup session. Please start again.", "error")
        return redirect(url_for("public.landing"))

    # Verify user is authenticated, with an identity signup can use
    if (refused := _signup_session_refusal("You must be signed in to create a tenant.")) is not None:
        return refused

    # Get form data
    publisher_name = request.form.get("publisher_name", "").strip()
    # The ad server the publisher chose; a request naming none creates the tenant with no
    # connection, never one on the mock.
    adapter_type = request.form.get("adapter", "").strip() or None

    # Validation
    wildcard_domain = _self_serve_wildcard_domain()
    if refusal := _signup_refusal(publisher_name, wildcard_domain):
        flash(refusal, "error")
        return redirect(url_for("public.signup_onboarding"))

    # Generate random subdomain and tenant ID (prevents subdomain squatting)
    # Format: 8 character hex (e.g., "a7f3d92b")
    import uuid

    tenant_id = str(uuid.uuid4())
    subdomain = tenant_id[:8]  # Use first 8 chars of UUID as subdomain

    # Ensure uniqueness (extremely rare collision, but check anyway)
    with get_db_session() as db_session:
        if TenantLookupRepository(db_session).find_by_id_or_subdomain(tenant_id, subdomain):
            # Collision detected (astronomically rare), retry with new UUID
            tenant_id = str(uuid.uuid4())
            subdomain = tenant_id[:8]

    # Get user info from session
    user_email = session.get("user")
    user_name = session.get("user_name", user_email.split("@")[0].title())
    email_domain = user_email.split("@")[1] if "@" in user_email else ""

    # Create tenant
    with get_db_session() as db_session:
        now = datetime.now(UTC)

        gam_refresh_token = None
        gam_network_code = None
        kevel_network_id = None
        kevel_api_key = None
        if adapter_type == "google_ad_manager" and session.get("gam_oauth_completed"):
            gam_refresh_token = session.pop("gam_refresh_token")
            gam_network_code = session.pop("gam_network_code", None)
            session.pop("gam_oauth_completed", None)
        elif adapter_type == "kevel":
            kevel_network_id = request.form.get("kevel_network_id", "").strip()
            kevel_api_key = request.form.get("kevel_api_key", "").strip()
            if not (kevel_network_id and kevel_api_key):
                kevel_network_id = kevel_api_key = None
                flash("Kevel configuration incomplete. You can configure it later in settings.", "warning")

        # Create tenant record
        tenant_setup = TenantSetup(
            tenant_id=tenant_id,
            name=publisher_name,
            subdomain=subdomain,
            virtual_host=f"{subdomain}.{wildcard_domain}",
            is_active=True,
            billing_plan="standard",
            enable_axe_signals=True,
            human_review_required=True,
            auto_approve_format_ids=["display_300x250_image", "display_728x90_image"],
            authorized_emails=[user_email.lower()],
            authorized_domains=[email_domain] if email_domain else None,
            adapter=adapter_type,
            gam_refresh_token=gam_refresh_token,
            gam_network_code=gam_network_code,
            kevel_network_id=kevel_network_id,
            kevel_api_key=kevel_api_key,
            admin_email=user_email,
            admin_name=user_name,
            admin_last_login=now,
            currency_limits=(CurrencyLimitSetup("USD", Decimal("100"), Decimal("10000")),),
        )
        new_tenant = build_tenant(tenant_setup, now=now)
        # Both ids are freshly generated above (a uuid4 and its first 8 chars), so a
        # collision here would be a generator accident, not two users racing for the
        # same name — the SELECT above is a paranoia fast path, not a claim check.
        # The user-facing subdomain race is answered in tenant_management_api.
        db_session.add(new_tenant)  # structural-guard: uniqueness-index-verdict - generated ids, no user race

        # Create the tenant's ad-server connection, when the publisher chose an ad server
        connection = build_connection(tenant_setup, now=now) if adapter_type else None
        if connection is not None:
            db_session.add(connection)

        # Create default currency limit (USD with $10,000 daily budget)
        currency_limit = build_currency_limits(tenant_id, tenant_setup.currency_limits)[0]
        db_session.add(currency_limit)

        # Create or update admin user
        # Adopt an existing user for this tenant rather than inserting.
        # uq_users_tenant_email is the authority, so the same adoption serves
        # the loser of a concurrent signup — and the savepoint keeps the
        # recovery from discarding the tenant, adapter config and currency
        # limit staged above (a session-wide rollback here would, and the
        # default principal added below carries an FK to the tenant).
        existing_user_stmt = select(User).filter_by(tenant_id=tenant_id, email=user_email.lower())

        def adopt_existing_user():
            existing_user = db_session.scalars(existing_user_stmt).first()
            if existing_user:
                existing_user.last_login = now
                existing_user.is_active = True
                logger.info(f"User {user_email} already exists for tenant {tenant_id}, updating last_login")
                return existing_user
            return None

        admin_user = build_admin_user(tenant_setup, now=now)
        adopted = resolve_or_write(
            db_session,
            conflict=adopt_existing_user,
            write=lambda: db_session.add(admin_user),
            constraint="uq_users_tenant_email",
        )
        if adopted is None:
            logger.info(f"Created new user {user_email} for tenant {tenant_id}")

        # Create default principal (for testing/demo purposes). Its token is shown once,
        # on the completion page; the row keeps the hash.
        default_principal, demo_token = PrincipalRepository(db_session, tenant_id).issue(
            principal_id=f"{tenant_id}_default",
            name=f"{publisher_name} Demo Principal",
            platform_mappings={
                "mock": {
                    "advertiser_id": f"default_{tenant_id[:8]}",
                    "advertiser_name": f"{publisher_name} Demo",
                }
            },
            created_at=now,
        )

        db_session.commit()

        # Clear signup flow session flags
        session.pop("signup_flow", None)
        session.pop("signup_step", None)

        # Set tenant context in session
        session["tenant_id"] = tenant_id
        session["is_tenant_admin"] = True
        session["role"] = "admin"

        logger.info(f"New tenant self-provisioned: {tenant_id} by {user_email}")

        # The plaintext token is rendered into THIS response body and stored nowhere.
        # A flash would put it in the signed session cookie, so it would leave the
        # server in a Set-Cookie header — and that cookie is signed, not encrypted,
        # and in production shared across subdomains (src/admin/app.py), so a flashed
        # credential is readable by anyone who holds the cookie. So there is no
        # flash, no session stash and no redirect: rendering here is what keeps the
        # credential in the response body alone.
        # The connection as stored, read back on this session: the one built above may have left
        # the session with a savepoint's snapshot (resolve_or_write) and cannot reload after commit.
        return render_template(
            "signup_complete.html",
            tenant=new_tenant,
            connection=tenant_connection(tenant_id, session=db_session),
            api_token=demo_token,
        )


@public_bp.route("/signup/complete")
def signup_complete():
    """Signup completion page with next steps; only for a user of the tenant it names."""
    tenant_id = request.args.get("tenant_id")
    if not tenant_id:
        return redirect(url_for("public.landing"))
    if (refusal := tenant_access_refusal(tenant_id)) is not None:
        return refusal

    # Get tenant info
    with get_db_session() as db_session:
        tenant = db_session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            flash("Tenant not found", "error")
            return redirect(url_for("public.landing"))
        # The connection the page offers to connect to GAM, or None while the tenant has
        # chosen no ad server.
        connection = tenant_connection(tenant_id, session=db_session)

    return render_template("signup_complete.html", tenant=tenant, connection=connection)
