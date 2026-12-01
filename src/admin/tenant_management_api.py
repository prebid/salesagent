"""Tenant Management API for managing tenants - Using direct SQL queries."""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, NotRequired, Required, TypedDict

from flask import Blueprint, Response, jsonify, request
from pydantic import ValidationError
from sqlalchemy import delete, select

from src.admin.auth_helpers import require_api_key_auth
from src.admin.form_validation import json_object_body
from src.admin.utils.url_policy import json_error_if_url_blocked
from src.core.config import get_settings
from src.core.database.database_session import get_db_session
from src.core.database.integrity import resolve_or_write
from src.core.database.models import (
    AdapterConfig,
    AuditLog,
    MediaBuy,
    Product,
    Tenant,
    User,
)
from src.core.database.repositories import TenantLookupRepository
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.tenant_config import TenantConfigRepository
from src.core.http_utils import validate_virtual_host
from src.core.operator_errors import FormIssue, InvalidFormInput
from src.core.schemas.advertising_policy import AdvertisingPolicy

logger = logging.getLogger(__name__)

# Create Blueprint
tenant_management_api = Blueprint("tenant_management_api", __name__, url_prefix="/api/v1/tenant-management")


require_tenant_management_api_key = require_api_key_auth(
    setting="tenant_management_api_key",
    config_key="tenant_management_api_key",
    header="X-Tenant-Management-API-Key",
)

# Webhook URLs an operator can set through this API. Every one of them is
# stored now and fetched later, so all three are graded by the same ingest-time
# egress policy on both create and update — one table, so the two paths cannot
# drift into covering different fields.
_WEBHOOK_URL_FIELDS = {
    "slack_webhook_url": "Slack webhook URL",
    "slack_audit_webhook_url": "Slack audit webhook URL",
    "hitl_webhook_url": "HITL webhook URL",
}


def _webhook_url_refusal(data: dict) -> tuple[Response, int] | None:
    """A 400 for the first webhook URL in *data* that fails egress policy, else ``None``.

    Absent and empty fields are skipped: on create they are simply not being
    set, and on update an empty value clears the webhook rather than pointing
    it somewhere.
    """
    for field_name, field_label in _WEBHOOK_URL_FIELDS.items():
        url = data.get(field_name)
        if url and (blocked := json_error_if_url_blocked(url, field_label)):
            return blocked
    return None


#: The key this API took the policy under before ``advertising_policy`` (GH #2697). Nothing
#: enforced what it stored, so a caller still sending it is refused, not silently ignored.
_RETIRED_POLICY_KEY = "policy_settings"


def _requested_advertising_policy(data: dict) -> AdvertisingPolicy | None:
    """The complete policy *data* sends as ``advertising_policy``, or ``None`` when it sends none.

    Validated here, at the edge, so nothing past it handles the policy as a dict. A policy
    that is not a complete ``AdvertisingPolicy`` and a request that still sends the retired
    key are both refused with ``InvalidFormInput`` (400), naming the field.
    """
    if _RETIRED_POLICY_KEY in data:
        raise InvalidFormInput(
            FormIssue(
                _RETIRED_POLICY_KEY,
                f"{_RETIRED_POLICY_KEY} is not accepted: send the complete policy as advertising_policy",
            )
        )
    if "advertising_policy" not in data:
        return None
    document = data["advertising_policy"]
    try:
        return AdvertisingPolicy.model_validate(document)
    except ValidationError as e:
        raise InvalidFormInput(*FormIssue.from_validation_error("advertising_policy", e, document)) from e


@tenant_management_api.route("/health", methods=["GET"])
@require_tenant_management_api_key
def health_check():
    """Health check endpoint for the tenant management API."""
    return jsonify({"status": "healthy", "timestamp": datetime.now(UTC).isoformat()})


class TenantSummary(TypedDict):
    """The fields this API reports for a tenant in its tenant list and in its tenant detail."""

    tenant_id: str
    name: str
    subdomain: str
    is_active: bool
    # The migrated tenants.billing_plan is nullable (initial_schema), like is_active below.
    billing_plan: str | None
    ad_server: str | None
    created_at: str


class TenantListEntry(TenantSummary):
    """One tenant in the body of ``list_tenants``."""

    adapter_configured: bool


class TenantListPayload(TypedDict):
    """The body of ``list_tenants``: every tenant, and how many there are."""

    tenants: list[TenantListEntry]
    count: int


class TenantSettingsDetail(TypedDict):
    """The settings ``get_tenant`` reports for a tenant."""

    enable_axe_signals: bool
    authorized_emails: list[str]
    authorized_domains: list[str]
    slack_webhook_url: str | None
    slack_audit_webhook_url: str | None
    hitl_webhook_url: str | None
    auto_approve_formats: list[str]
    human_review_required: bool
    advertising_policy: dict[str, Any] | None


class TenantAdapterDetail(TypedDict, total=False):
    """The adapter ``get_tenant`` reports for a tenant: its type, and that type's settings that are no secret."""

    adapter_type: Required[str]
    created_at: Required[str | None]
    gam_network_code: str | None
    has_refresh_token: bool
    gam_trafficker_id: str | None
    gam_manual_approval_required: bool
    kevel_network_id: str | None
    has_api_key: bool
    kevel_manual_approval_required: bool
    triton_station_id: str | None


class TenantDetail(TenantSummary):
    """The body of ``get_tenant``; ``adapter_config`` is there when the tenant has one."""

    billing_contact: str | None
    updated_at: str | None
    settings: TenantSettingsDetail
    principals_count: int
    adapter_config: NotRequired[TenantAdapterDetail]


def tenant_summary(tenant: Tenant) -> TenantSummary:
    """*tenant*'s :class:`TenantSummary`."""
    return {
        "tenant_id": tenant.tenant_id,
        "name": tenant.name,
        "subdomain": tenant.subdomain,
        # The migrated tenants.is_active is nullable (initial_schema), and a NULL reads as False.
        "is_active": bool(tenant.is_active),
        "billing_plan": tenant.billing_plan,
        "ad_server": tenant.ad_server,
        "created_at": tenant.created_at.isoformat(),
    }


@tenant_management_api.route("/tenants", methods=["GET"])
@require_tenant_management_api_key
def list_tenants() -> Response:
    """List all tenants."""
    with get_db_session() as db_session:
        tenants: list[TenantListEntry] = [
            {**tenant_summary(tenant), "adapter_configured": tenant.adapter_config is not None}
            for tenant in TenantLookupRepository(db_session).list_all()
        ]

    payload: TenantListPayload = {"tenants": tenants, "count": len(tenants)}
    return jsonify(payload)


@tenant_management_api.route("/tenants", methods=["POST"])
@require_tenant_management_api_key
def create_tenant():
    """Create a new tenant."""

    from src.core.database.models import AdapterConfig

    with get_db_session() as db_session:
        data = request.get_json()

        # Validate required fields. virtual_host is among them because it is the only
        # way a request can name the tenant being created, and nothing derives one.
        required_fields = ["name", "subdomain", "ad_server", "virtual_host"]
        for field in required_fields:
            if field not in data:
                return jsonify({"error": f"Missing required field: {field}"}), 400

        # Presence is not shape. The key being there admits "" and "https://evil.com";
        # validate_virtual_host raises InvalidVirtualHost for those, which the admin error
        # handler answers 400 with its MESSAGE and the field it names. The folded host it
        # returns is the one the lookups below compare.
        data["virtual_host"] = validate_virtual_host(data["virtual_host"])

        if blocked := _webhook_url_refusal(data):
            return blocked
        advertising_policy = _requested_advertising_policy(data)

        # Generate tenant ID
        tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"

        # Handle authorized emails - automatically add creator's email
        email_list = data.get("authorized_emails", [])
        creator_email = data.get("creator_email")
        if creator_email and creator_email not in email_list:
            email_list.append(creator_email)

        domain_list = data.get("authorized_domains", [])

        # Validate access control - prevent tenant lockout
        if not email_list and not domain_list:
            if creator_email:
                # Auto-add creator as fallback with warning
                email_list.append(creator_email)
                logger.warning(
                    f"No access control specified for tenant {data['name']}, auto-adding creator {creator_email}"
                )
            else:
                return (
                    jsonify(
                        {
                            "error": "Must specify at least one authorized email or domain. "
                            "Provide 'authorized_emails', 'authorized_domains', or 'creator_email'."
                        }
                    ),
                    400,
                )

        # Create tenant
        new_tenant = Tenant(
            tenant_id=tenant_id,
            name=data["name"],
            subdomain=data["subdomain"],
            virtual_host=data["virtual_host"],
            ad_server=data["ad_server"],
            is_active=data.get("is_active", True),
            billing_plan=data.get("billing_plan", "standard"),
            billing_contact=data.get("billing_contact"),
            # Note: max_daily_budget moved to currency_limits table (per models.py line 55)
            enable_axe_signals=data.get("enable_axe_signals", True),
            # JSONType/JSONB columns take lists/dicts directly. json.dumps
            # here hands the type a STRING, which its bind coerces to {} —
            # an object the tenants array CHECK constraints reject, so on a
            # migrated schema these writes failed outright.
            authorized_emails=email_list,
            authorized_domains=domain_list,
            slack_webhook_url=data.get("slack_webhook_url"),
            slack_audit_webhook_url=data.get("slack_audit_webhook_url"),
            hitl_webhook_url=data.get("hitl_webhook_url"),
            auto_approve_format_ids=data.get("auto_approve_format_ids", ["display_300x250_image"]),
            human_review_required=data.get("human_review_required", True),
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            # Set default measurement provider (Publisher Ad Server)
            measurement_providers={"providers": ["Publisher Ad Server"], "default": "Publisher Ad Server"},
        )

        # This route had no duplicate-subdomain pre-check at all, so every
        # collision — race or not — fell through to the 500 below. The
        # helper invokes `conflict` on both paths, so the check has to be a
        # real query: a callable that unconditionally answered 409 would
        # answer 409 before ever writing.
        # The pre-check has to see every collision the INSERT can cause, which is this
        # helper's stated corollary: a duplicate host trips
        # `ux_tenants_virtual_host_name`, so a subdomain-only check would report a taken
        # host as free and let it reach the `except` below as a 500.
        def host_or_subdomain_taken():
            lookup = TenantLookupRepository(db_session)
            if lookup.find_by_virtual_host(data["virtual_host"]):
                return jsonify({"error": "virtual_host already in use", "field": "virtual_host"}), 409
            if lookup.find_by_subdomain(data["subdomain"]):
                return jsonify({"error": "Subdomain already exists"}), 409
            return None

        # Only the tenant INSERT is contested. The adapter config and default
        # principal are added after, so a conflict returns 409 before they
        # are ever staged.
        conflict = resolve_or_write(
            db_session,
            conflict=host_or_subdomain_taken,
            write=lambda: db_session.add(new_tenant),
            constraint=("tenants_subdomain_key", "ux_tenants_virtual_host_name"),
        )
        if conflict is not None:
            return conflict
        if advertising_policy is not None:
            TenantConfigRepository(db_session, tenant_id).save_advertising_policy(advertising_policy)

        # Create adapter config
        adapter_type = data["ad_server"]

        # Insert adapter config with appropriate fields based on type
        if adapter_type == "google_ad_manager":
            new_adapter = AdapterConfig(
                tenant_id=tenant_id,
                adapter_type=adapter_type,
                gam_network_code=data.get("gam_network_code"),
                gam_refresh_token=data.get("gam_refresh_token"),
                gam_trafficker_id=data.get("gam_trafficker_id"),
                gam_manual_approval_required=data.get("gam_manual_approval_required", False),
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            # NOTE: gam_company_id removed - advertiser_id is per-principal in platform_mappings
        elif adapter_type == "kevel":
            new_adapter = AdapterConfig(
                tenant_id=tenant_id,
                adapter_type=adapter_type,
                kevel_network_id=data.get("kevel_network_id"),
                kevel_api_key=data.get("kevel_api_key"),
                kevel_manual_approval_required=data.get("kevel_manual_approval_required", False),
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        elif adapter_type == "triton":
            new_adapter = AdapterConfig(
                tenant_id=tenant_id,
                adapter_type=adapter_type,
                triton_station_id=data.get("triton_station_id"),
                triton_api_key=data.get("triton_api_key"),
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        else:  # mock or other
            new_adapter = AdapterConfig(
                tenant_id=tenant_id,
                adapter_type=adapter_type,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )

        db_session.add(new_adapter)

        # Create default principal if requested
        principal_token = None
        if data.get("create_default_principal", True):
            principal_id = f"principal_{uuid.uuid4().hex[:8]}"

            # Add a default platform mapping based on the adapter type
            default_mappings = {}
            if adapter_type == "google_ad_manager":
                # For GAM, add a placeholder advertiser ID
                default_mappings = {"google_ad_manager": {"advertiser_id": "placeholder"}}
            elif adapter_type == "kevel":
                default_mappings = {"kevel": {"advertiser_id": "placeholder"}}
            elif adapter_type == "triton":
                default_mappings = {"triton": {"advertiser_id": "placeholder"}}
            else:
                # For mock and others
                default_mappings = {"mock": {"advertiser_id": "default"}}

            # The token is returned once, in the result; the row keeps its hash.
            new_principal, principal_token = PrincipalRepository(db_session, tenant_id).issue(
                principal_id=principal_id,
                name=f"{data['name']} Default Principal",
                platform_mappings=default_mappings,
                created_at=datetime.now(UTC),
            )

        db_session.commit()

        result = {
            "tenant_id": tenant_id,
            "name": data["name"],
            "subdomain": data["subdomain"],
            # The DEPLOYMENT's admin URL plus this tenant's path. It used to be built
            # from the subdomain -- the last site deriving a URL from that column, which
            # nothing routes by (#2191): a tenant is named by its Host against
            # virtual_host or by its id. `admin_ui_url` is where the admin UI actually
            # answers, and the tenant is a path under it, not a host beside it.
            "admin_ui_url": f"{get_settings().runtime.admin_ui_url.rstrip('/')}/admin/tenant/{tenant_id}",
        }

        if principal_token:
            result["default_principal_token"] = principal_token

        return jsonify(result), 201


@tenant_management_api.route("/tenants/<tenant_id>", methods=["GET"])
@require_tenant_management_api_key
def get_tenant(tenant_id: str) -> Response | tuple[Response, int]:
    """Get details for a specific tenant."""
    with get_db_session() as db_session:
        # Get tenant details
        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(stmt).first()

        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        detail: TenantDetail = {
            **tenant_summary(tenant),
            "billing_contact": tenant.billing_contact,
            "updated_at": tenant.updated_at.isoformat() if tenant.updated_at else None,
            "settings": {
                # Note: max_daily_budget moved to currency_limits table (per models.py line 55)
                "enable_axe_signals": bool(tenant.enable_axe_signals),
                "authorized_emails": tenant.authorized_emails if tenant.authorized_emails else [],
                "authorized_domains": tenant.authorized_domains if tenant.authorized_domains else [],
                "slack_webhook_url": tenant.slack_webhook_url,
                "slack_audit_webhook_url": tenant.slack_audit_webhook_url,
                "hitl_webhook_url": tenant.hitl_webhook_url,
                "auto_approve_formats": (tenant.auto_approve_format_ids if tenant.auto_approve_format_ids else []),
                "human_review_required": bool(tenant.human_review_required),
                # The policy the operator saved on the Policy page, or None for none saved.
                "advertising_policy": (
                    tenant.advertising_policy.model_dump(mode="json") if tenant.advertising_policy else None
                ),
            },
            "principals_count": PrincipalRepository(db_session, tenant_id).count(),
        }

        # Get adapter config
        adapter_stmt = select(AdapterConfig).filter_by(tenant_id=tenant_id)
        adapter = db_session.scalars(adapter_stmt).first()
        if adapter:
            adapter_data: TenantAdapterDetail = {
                "adapter_type": adapter.adapter_type,
                "created_at": adapter.created_at.isoformat() if adapter.created_at else None,
            }

            if adapter.adapter_type == "google_ad_manager":
                adapter_data.update(
                    {
                        "gam_network_code": adapter.gam_network_code,
                        "has_refresh_token": bool(adapter._gam_refresh_token),
                        "gam_trafficker_id": adapter.gam_trafficker_id,
                        "gam_manual_approval_required": bool(adapter.gam_manual_approval_required),
                    }
                )
                # NOTE: gam_company_id removed - advertiser_id is per-principal in platform_mappings
            elif adapter.adapter_type == "kevel":
                adapter_data.update(
                    {
                        "kevel_network_id": adapter.kevel_network_id,
                        "has_api_key": bool(adapter.kevel_api_key),
                        "kevel_manual_approval_required": bool(adapter.kevel_manual_approval_required),
                    }
                )
            elif adapter.adapter_type == "triton":
                adapter_data.update(
                    {"triton_station_id": adapter.triton_station_id, "has_api_key": bool(adapter.triton_api_key)}
                )
            detail["adapter_config"] = adapter_data

        return jsonify(detail)


@tenant_management_api.route("/tenants/<tenant_id>", methods=["PUT"])
@require_tenant_management_api_key
def update_tenant(tenant_id):
    """Update a tenant."""
    with get_db_session() as db_session:
        # Check if tenant exists
        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(stmt).first()
        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        data = request.get_json()

        if blocked := _webhook_url_refusal(data):
            return blocked
        advertising_policy = _requested_advertising_policy(data)

        # Update fields based on provided data
        if "name" in data:
            tenant.name = data["name"]
        if "is_active" in data:
            tenant.is_active = data["is_active"]
        if "billing_plan" in data:
            tenant.billing_plan = data["billing_plan"]
        if "billing_contact" in data:
            tenant.billing_contact = data["billing_contact"]
        # Note: max_daily_budget moved to currency_limits table (per models.py line 55)
        if "enable_axe_signals" in data:
            tenant.enable_axe_signals = data["enable_axe_signals"]
        # JSONType/JSONB columns take the list directly — json.dumps here
        # stores a JSON-encoded STRING, which breaks the jsonb operators
        # behind TenantConfigRepository's atomic list mutations.
        if "authorized_emails" in data:
            tenant.authorized_emails = data["authorized_emails"]  # noqa: authorized-list-assign — whole-list REPLACE semantics of the management API
        if "authorized_domains" in data:
            tenant.authorized_domains = data["authorized_domains"]  # noqa: authorized-list-assign — whole-list REPLACE semantics of the management API
        if "slack_webhook_url" in data:
            tenant.slack_webhook_url = data["slack_webhook_url"]
        if "slack_audit_webhook_url" in data:
            tenant.slack_audit_webhook_url = data["slack_audit_webhook_url"]
        if "hitl_webhook_url" in data:
            tenant.hitl_webhook_url = data["hitl_webhook_url"]
        if "auto_approve_format_ids" in data:
            tenant.auto_approve_format_ids = data["auto_approve_format_ids"]
        if "human_review_required" in data:
            tenant.human_review_required = data["human_review_required"]

        if advertising_policy is not None:
            TenantConfigRepository(db_session, tenant_id).save_advertising_policy(advertising_policy)

        # Always update the updated_at timestamp
        tenant.updated_at = datetime.now(UTC)

        # Update adapter config if provided
        if "adapter_config" in data:
            adapter_data = data["adapter_config"]

            # Get current adapter
            stmt = select(AdapterConfig).filter_by(tenant_id=tenant_id)
            adapter = db_session.scalars(stmt).first()

            if adapter:
                if adapter.adapter_type == "google_ad_manager":
                    if "gam_network_code" in adapter_data:
                        adapter.gam_network_code = adapter_data["gam_network_code"]
                    if "gam_refresh_token" in adapter_data:
                        adapter.gam_refresh_token = adapter_data["gam_refresh_token"]
                    # NOTE: gam_company_id removed - advertiser_id is per-principal in platform_mappings
                    if "gam_trafficker_id" in adapter_data:
                        adapter.gam_trafficker_id = adapter_data["gam_trafficker_id"]
                    if "gam_manual_approval_required" in adapter_data:
                        adapter.gam_manual_approval_required = adapter_data["gam_manual_approval_required"]

                elif adapter.adapter_type == "kevel":
                    if "kevel_network_id" in adapter_data:
                        adapter.kevel_network_id = adapter_data["kevel_network_id"]
                    if "kevel_api_key" in adapter_data:
                        adapter.kevel_api_key = adapter_data["kevel_api_key"]
                    if "kevel_manual_approval_required" in adapter_data:
                        adapter.kevel_manual_approval_required = adapter_data["kevel_manual_approval_required"]

                elif adapter.adapter_type == "triton":
                    if "triton_station_id" in adapter_data:
                        adapter.triton_station_id = adapter_data["triton_station_id"]
                    if "triton_api_key" in adapter_data:
                        adapter.triton_api_key = adapter_data["triton_api_key"]

                # The mock adapter has no connection fields this API can set.

                adapter.updated_at = datetime.now(UTC)

        db_session.commit()

        return jsonify(
            {
                "tenant_id": tenant_id,
                "name": tenant.name,
                "updated_at": tenant.updated_at.isoformat() if tenant.updated_at else None,
            }
        )


@tenant_management_api.route("/tenants/<tenant_id>", methods=["DELETE"])
@require_tenant_management_api_key
def delete_tenant(tenant_id):
    """Delete a tenant (soft delete by default)."""
    with get_db_session() as db_session:
        # Check if tenant exists
        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(stmt).first()
        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        # Soft delete by default
        hard_delete = request.args.get("hard_delete", "false").lower() == "true"

        # Check request body for hard_delete flag (not query params)
        data = json_object_body()
        hard_delete = data.get("hard_delete", False)

        if hard_delete:
            # Delete related records first due to foreign key constraints
            db_session.execute(delete(AdapterConfig).where(AdapterConfig.tenant_id == tenant_id))
            PrincipalRepository(db_session, tenant_id).delete_all()
            db_session.execute(delete(Product).where(Product.tenant_id == tenant_id))
            db_session.execute(delete(MediaBuy).where(MediaBuy.tenant_id == tenant_id))
            db_session.execute(delete(AuditLog).where(AuditLog.tenant_id == tenant_id))
            db_session.execute(delete(User).where(User.tenant_id == tenant_id))

            # Finally delete the tenant
            db_session.delete(tenant)
            message = "Tenant and all related data permanently deleted"
        else:
            # Just mark as inactive
            tenant.is_active = False
            tenant.updated_at = datetime.now(UTC)
            message = "Tenant deactivated successfully"

        db_session.commit()

        return jsonify({"message": message, "tenant_id": tenant_id})
