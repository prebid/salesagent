"""Tenant Management API for managing tenants - Using direct SQL queries."""

import logging
import uuid
from datetime import UTC, datetime

from flask import Blueprint, jsonify, request
from sqlalchemy import delete, select

from src.admin.auth_helpers import require_api_key_auth
from src.admin.form_validation import json_object_body, validated_form_document
from src.admin.utils.url_policy import require_allowed_url
from src.core.config import get_settings
from src.core.database.database_session import get_db_session
from src.core.database.integrity import resolve_or_write
from src.core.database.models import (
    AdServerConnection,
    AuditLog,
    MediaBuy,
    Product,
    Tenant,
    User,
)
from src.core.database.repositories import TenantLookupRepository
from src.core.database.repositories.ad_server_connection import ConnectionRepository
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.tenant_config import TenantConfigRepository
from src.core.helpers.adapter_helpers import seller_connections
from src.core.http_utils import validate_virtual_host
from src.core.operator_errors import FormIssue, InvalidFormInput
from src.core.schemas.advertising_policy import AdvertisingPolicy
from src.services.tenant_provisioning import TenantSetup, build_connection, build_tenant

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


def _require_allowed_webhook_urls(data: dict) -> None:
    """Refuse the first webhook URL in *data* that fails egress policy.

    Absent and empty fields are skipped: on create they are simply not being
    set, and on update an empty value clears the webhook rather than pointing
    it somewhere.
    """
    for field_name, field_label in _WEBHOOK_URL_FIELDS.items():
        if url := data.get(field_name):
            require_allowed_url(url, field_label)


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
    return validated_form_document(AdvertisingPolicy, "advertising_policy", document)


#: The connection fields this API sets, by adapter type. The mock adapter has none.
_CONNECTION_FIELDS: dict[str, tuple[str, ...]] = {
    "google_ad_manager": (
        "gam_network_code",
        "gam_refresh_token",
        "gam_trafficker_id",
        "gam_manual_approval_required",
    ),
    "kevel": ("kevel_network_id", "kevel_api_key", "kevel_manual_approval_required"),
    "triton": ("triton_station_id", "triton_api_key"),
}

#: Keys the API took before a tenant had connections. A client still sending one is told,
#: rather than having the write dropped.
_RETIRED_KEYS = ("ad_server", "adapter_config", *{field for fields in _CONNECTION_FIELDS.values() for field in fields})


def _refuse_retired_keys(data: dict) -> None:
    retired = sorted(key for key in _RETIRED_KEYS if key in data)
    if retired:
        raise InvalidFormInput(
            *(
                FormIssue(
                    key,
                    "A tenant's ad server is a connection: send it in 'connection' (create) or 'connections' (update)",
                )
                for key in retired
            )
        )


def _connection_fields(connection_data: dict, adapter_type: str, *, field: str) -> dict:
    """The settable fields in *connection_data* for *adapter_type*; any other key is refused."""
    settable = _CONNECTION_FIELDS.get(adapter_type, ())
    unknown = sorted(set(connection_data) - {"adapter_type", "connection_id", *settable})
    if unknown:
        raise InvalidFormInput(*(FormIssue(f"{field}.{key}", f"not a {adapter_type} setting") for key in unknown))
    return {key: connection_data[key] for key in settable if key in connection_data}


def _connection_view(connection: AdServerConnection) -> dict:
    """One connection as this API answers it; a secret appears only as whether it is stored."""
    view: dict[str, object] = {
        "connection_id": connection.connection_id,
        "adapter_type": connection.adapter_type,
        "created_at": connection.created_at.isoformat() if connection.created_at else None,
    }
    if connection.adapter_type == "google_ad_manager":
        view.update(
            gam_network_code=connection.gam_network_code,
            has_refresh_token=bool(connection._gam_refresh_token),
            gam_trafficker_id=connection.gam_trafficker_id,
            gam_manual_approval_required=bool(connection.gam_manual_approval_required),
        )
    elif connection.adapter_type == "kevel":
        view.update(
            kevel_network_id=connection.kevel_network_id,
            has_api_key=bool(connection.kevel_api_key),
            kevel_manual_approval_required=bool(connection.kevel_manual_approval_required),
        )
    elif connection.adapter_type == "triton":
        view.update(triton_station_id=connection.triton_station_id, has_api_key=bool(connection.triton_api_key))
    return view


@tenant_management_api.route("/health", methods=["GET"])
@require_tenant_management_api_key
def health_check():
    """Health check endpoint for the tenant management API."""
    return jsonify({"status": "healthy", "timestamp": datetime.now(UTC).isoformat()})


@tenant_management_api.route("/tenants", methods=["GET"])
@require_tenant_management_api_key
def list_tenants():
    """List all tenants."""
    with get_db_session() as db_session:
        stmt = select(
            Tenant.tenant_id,
            Tenant.name,
            Tenant.subdomain,
            Tenant.is_active,
            Tenant.billing_plan,
            Tenant.created_at,
        ).order_by(Tenant.created_at.desc())
        tenants_query = db_session.execute(stmt)

        results = []
        for row in tenants_query:
            results.append(
                {
                    "tenant_id": row.tenant_id,
                    "name": row.name,
                    "subdomain": row.subdomain,
                    "is_active": bool(row.is_active),
                    "billing_plan": row.billing_plan,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "connections": [
                        _connection_view(connection)
                        for connection in seller_connections(row.tenant_id, session=db_session)
                    ],
                }
            )

        return jsonify({"tenants": results, "count": len(results)})


@tenant_management_api.route("/tenants", methods=["POST"])
@require_tenant_management_api_key
def create_tenant():
    """Create a new tenant."""

    with get_db_session() as db_session:
        data = request.get_json()

        # Validate required fields. virtual_host is among them because it is the only
        # way a request can name the tenant being created, and nothing derives one.
        required_fields = ["name", "subdomain", "virtual_host"]
        for field in required_fields:
            if field not in data:
                return jsonify({"error": f"Missing required field: {field}"}), 400
        _refuse_retired_keys(data)

        # The tenant's ad server, as one connection; without one the tenant has chosen none.
        connection_data = data.get("connection")
        if connection_data is not None and not (
            isinstance(connection_data, dict) and isinstance(connection_data.get("adapter_type"), str)
        ):
            return jsonify({"error": "'connection' must be an object naming its 'adapter_type'"}), 400
        adapter_type = connection_data["adapter_type"] if connection_data else None
        connection_fields = (
            _connection_fields(connection_data, adapter_type, field="connection") if connection_data else {}
        )
        # The default principal is an advertiser on the tenant's ad server, so it needs one.
        create_default_principal = data.get("create_default_principal", connection_data is not None)
        if create_default_principal and connection_data is None:
            return jsonify(
                {"error": "A default principal needs the tenant's ad server: send 'connection'", "field": "connection"}
            ), 400

        # Presence is not shape. The key being there admits "" and "https://evil.com";
        # validate_virtual_host raises InvalidVirtualHost for those, which the admin error
        # handler answers 400 with its MESSAGE and the field it names. The folded host it
        # returns is the one the lookups below compare.
        data["virtual_host"] = validate_virtual_host(data["virtual_host"])

        _require_allowed_webhook_urls(data)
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
        tenant_setup = TenantSetup(
            tenant_id=tenant_id,
            name=data["name"],
            subdomain=data["subdomain"],
            virtual_host=data["virtual_host"],
            is_active=data.get("is_active", True),
            billing_plan=data.get("billing_plan", "standard"),
            billing_contact=data.get("billing_contact"),
            enable_axe_signals=data.get("enable_axe_signals", True),
            authorized_emails=email_list,
            authorized_domains=domain_list,
            slack_webhook_url=data.get("slack_webhook_url"),
            slack_audit_webhook_url=data.get("slack_audit_webhook_url"),
            hitl_webhook_url=data.get("hitl_webhook_url"),
            auto_approve_format_ids=data.get("auto_approve_format_ids", ["display_300x250_image"]),
            human_review_required=data.get("human_review_required", True),
            measurement_providers={"providers": ["Publisher Ad Server"], "default": "Publisher Ad Server"},
            adapter=adapter_type,
            advertising_policy=advertising_policy,
            **connection_fields,
        )
        new_tenant = build_tenant(tenant_setup, now=datetime.now(UTC))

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

        connection = build_connection(tenant_setup) if adapter_type is not None else None
        if connection is not None:
            db_session.add(connection)

        # The default principal: an advertiser on the tenant's ad server, chosen in the Admin UI.
        principal_token = None
        if create_default_principal:
            # The token is returned once, in the result; the row keeps its hash.
            new_principal, principal_token = PrincipalRepository(db_session, tenant_id).issue(
                principal_id=f"principal_{uuid.uuid4().hex[:8]}",
                name=f"{data['name']} Default Principal",
                platform_mappings={adapter_type: {"advertiser_id": "placeholder"}},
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
            "connections": [_connection_view(connection)] if connection is not None else [],
        }

        if principal_token:
            result["default_principal_token"] = principal_token

        return jsonify(result), 201


@tenant_management_api.route("/tenants/<tenant_id>", methods=["GET"])
@require_tenant_management_api_key
def get_tenant(tenant_id):
    """Get details for a specific tenant."""
    with get_db_session() as db_session:
        # Get tenant details
        stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(stmt).first()

        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        result = {
            "tenant_id": tenant.tenant_id,
            "name": tenant.name,
            "subdomain": tenant.subdomain,
            "is_active": bool(tenant.is_active),
            "billing_plan": tenant.billing_plan,
            "billing_contact": tenant.billing_contact,
            "connections": [
                _connection_view(connection) for connection in seller_connections(tenant_id, session=db_session)
            ],
            "created_at": tenant.created_at.isoformat() if tenant.created_at else None,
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
        }

        # Get principals count
        result["principals_count"] = PrincipalRepository(db_session, tenant_id).count()

        return jsonify(result)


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

        _refuse_retired_keys(data)
        _require_allowed_webhook_urls(data)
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

        # Each connection the request names, by id; one the tenant lacks is ConnectionNotFound (404).
        connections = ConnectionRepository(db_session, tenant_id)
        for index, connection_data in enumerate(data.get("connections", [])):
            connection = connections.get(connection_data["connection_id"])
            fields = _connection_fields(connection_data, connection.adapter_type, field=f"connections[{index}]")
            for key, value in fields.items():
                setattr(connection, key, value)
            connection.updated_at = datetime.now(UTC)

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
            PrincipalRepository(db_session, tenant_id).delete_all()
            db_session.execute(delete(Product).where(Product.tenant_id == tenant_id))
            # After the products, which reference their connection.
            db_session.execute(delete(AdServerConnection).where(AdServerConnection.tenant_id == tenant_id))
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
