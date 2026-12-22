"""
Sync API endpoints for background inventory/targeting synchronization.

Provides tenant management API endpoints for:
- Triggering sync jobs
- Checking sync status
- Getting sync history
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import func, select

from src.adapters import gam
from src.admin.auth_helpers import api_key_prefix, mint_stored_api_key, require_api_key_auth
from src.admin.form_validation import form_number, json_object_body, refuse_unapplied_sync_limits
from src.core.adapter_factory import Sellers, configured_ad_server, seller_ad_servers_doing
from src.core.database.models import SyncJob, Tenant
from src.core.database.repositories.sync_job import SyncJobRepository
from src.core.database.repositories.tenant_lookup import TenantLookupRepository
from src.core.operator_errors import FormIssue, InvalidFormInput
from src.core.resolved_identity import seller_identity
from src.services.gam_inventory_service import db_session as gam_db_session

logger = logging.getLogger(__name__)

# Create Blueprint
sync_api = Blueprint("sync_api", __name__, url_prefix="/api/v1/sync")

# Get database session
db_session = gam_db_session

#: The ``superadmin_config`` row holding this API key's digest. Named once: the
#: decorator below and the mint/prefix helpers at the bottom must agree on it.
SYNC_API_CONFIG_KEY = "api_key"

#: The ``sync_type`` values the trigger route runs.
SYNC_TYPES = ("full", "inventory", "targeting", "selective")

#: The inventory kinds a selective sync reads (``InventorySync.selective``).
SELECTIVE_KINDS = ("ad_units", "placements", "labels", "custom_targeting", "audience_segments")

require_sync_api_key = require_api_key_auth(
    setting="sync_api_key",
    config_key=SYNC_API_CONFIG_KEY,
    header="X-API-Key",
)


def _job_answer(job: SyncJob) -> dict[str, Any]:
    """The sync job *job* as this API answers it: the one shape the trigger, status and history routes share."""
    answer: dict[str, Any] = {
        "sync_id": job.sync_id,
        "tenant_id": job.tenant_id,
        "adapter_type": job.adapter_type,
        "sync_type": job.sync_type,
        "status": job.status,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "triggered_by": job.triggered_by,
        "triggered_by_id": job.triggered_by_id,
    }
    if job.completed_at:
        answer["completed_at"] = job.completed_at.isoformat()
        answer["duration_seconds"] = (job.completed_at - job.started_at).total_seconds()
    if job.summary:
        answer["summary"] = json.loads(job.summary)
    if job.error_message:
        answer["error"] = job.error_message
    return answer


def _sync_request(data: dict[str, Any], sync_type: str) -> tuple[bool, list[str], int, int | None]:
    """``force``, the kinds and the two limits *data* sends, each checked against its type before the ad
    server is asked: a kind list sent as text would be read letter by letter, a limit sent as text
    would fail after the ad server's calls, and the text "false" would count as forcing.

    Raises:
        InvalidFormInput: A value that is not of its field's type, or out of its range.
    """
    force = data.get("force", False)
    if not isinstance(force, bool):
        raise InvalidFormInput(FormIssue("force", "force must be true or false"))
    sync_types = data.get("sync_types", [])
    if sync_type == "selective" and not sync_types:
        raise InvalidFormInput(FormIssue("sync_types", "sync_types is required for a selective sync"))
    if not isinstance(sync_types, list) or not set(sync_types) <= set(SELECTIVE_KINDS):
        raise InvalidFormInput(
            FormIssue("sync_types", f"sync_types must be a list drawn from {', '.join(SELECTIVE_KINDS)}")
        )
    custom_targeting_limit = form_number(
        int, "custom_targeting_limit", data.get("custom_targeting_limit", 1000), min_val=1
    )
    raw_segment_limit = data.get("audience_segment_limit")
    audience_segment_limit = (
        None if raw_segment_limit is None else form_number(int, "audience_segment_limit", raw_segment_limit, min_val=1)
    )
    return force, sync_types, custom_targeting_limit, audience_segment_limit


@sync_api.route("/trigger/<tenant_id>", methods=["POST"])
@require_sync_api_key
def trigger_sync(tenant_id: str) -> tuple[Response, int]:
    """
    Trigger an inventory sync for a tenant.

    Request body:
    {
        "sync_type": "full" | "inventory" | "targeting" | "selective",
        "force": true/false,  # Force sync even if recent sync exists
        "sync_types": ["ad_units", "placements", "labels", "custom_targeting", "audience_segments"],  # For selective sync
        "custom_targeting_limit": 1000,  # Selective sync only: max values per key (default 1000)
        "audience_segment_limit": null  # Selective sync only: max audience segments (null = unlimited)
    }

    A full or inventory sync fetches no custom targeting values and bounds no audience segments, so
    a limit posted for one is refused for its field rather than taken and not applied.
    """
    try:
        # Validate tenant exists and has GAM configured
        db_session.remove()  # Start fresh

        tenant_stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(tenant_stmt).first()
        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        # The tenant's ad server, configured, and its inventory sync: each state of the record is
        # refused as a conflict, and an ad server that syncs no inventory refuses the sync. The
        # sync acts for no buyer, the seller itself, resolved here where the work starts.
        inventory_sync = configured_ad_server(tenant_id).adapter(seller_identity(tenant_id)).inventory_sync

        # Get request parameters
        data = json_object_body()
        sync_type = data.get("sync_type", "full")
        if sync_type not in SYNC_TYPES:
            raise InvalidFormInput(FormIssue("sync_type", f"sync_type must be one of {', '.join(SYNC_TYPES)}"))
        refuse_unapplied_sync_limits(data, applied=sync_type == "selective")
        force, sync_types, custom_targeting_limit, audience_segment_limit = _sync_request(data, sync_type)

        # Check for recent sync if not forcing
        if not force:
            today = datetime.now(UTC).replace(hour=0, minute=0, second=0)
            recent_sync = SyncJobRepository(db_session(), tenant_id).find_recent(None, today)

            if recent_sync:
                if recent_sync.status == "running":
                    return jsonify({"message": "Sync already in progress", "sync_id": recent_sync.sync_id}), 409
                elif recent_sync.completed_at:
                    return (
                        jsonify(
                            {
                                "message": "Recent sync exists",
                                "sync_id": recent_sync.sync_id,
                                "completed_at": recent_sync.completed_at.isoformat(),
                            }
                        ),
                        200,
                    )

        # The sync records its job; a failed sync raises SyncFailed, which the admin error handler
        # answers with the text the job stores. The answer is the job as it was recorded.
        if sync_type == "full":
            sync_id = inventory_sync.full(force=force)
        elif sync_type == "selective":
            sync_id = inventory_sync.selective(
                kinds=sync_types,
                custom_targeting_limit=custom_targeting_limit,
                audience_segment_limit=audience_segment_limit,
            )
        else:
            # "inventory", and "targeting", which maps to an inventory sync for now
            sync_id = inventory_sync.inventory(force=force)

        db_session.remove()  # the sync wrote the job in units of its own
        jobs = SyncJobRepository(db_session(), tenant_id)
        return jsonify(_job_answer(jobs.require(jobs.get, sync_id))), 200

    finally:
        db_session.remove()


@sync_api.route("/status/<sync_id>", methods=["GET"])
@require_sync_api_key
def get_sync_status(sync_id: str) -> tuple[Response, int]:
    """Get status of a specific sync job."""
    try:
        db_session.remove()  # Start fresh

        stmt = select(SyncJob).filter_by(sync_id=sync_id)
        sync_job = db_session.scalars(stmt).first()
        if not sync_job:
            return jsonify({"error": "Sync job not found"}), 404

        return jsonify(_job_answer(sync_job)), 200

    finally:
        db_session.remove()


@sync_api.route("/history/<tenant_id>", methods=["GET"])
@require_sync_api_key
def get_sync_history(tenant_id: str) -> tuple[Response, int]:
    """
    Get sync history for a tenant.

    Query parameters:
    - limit: Number of records to return (default: 10)
    - offset: Offset for pagination (default: 0)
    - status: Filter by status (optional)
    """
    try:
        db_session.remove()  # Start fresh

        # Get query parameters
        limit = int(request.args.get("limit", 10))
        offset = int(request.args.get("offset", 0))
        status_filter = request.args.get("status")

        # Build query
        stmt = select(SyncJob).filter_by(tenant_id=tenant_id)

        if status_filter:
            stmt = stmt.filter_by(status=status_filter)

        # Get total count
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = db_session.scalar(count_stmt)

        # Get results
        stmt = stmt.order_by(SyncJob.started_at.desc()).limit(limit).offset(offset)
        sync_jobs = db_session.scalars(stmt).all()

        results = [_job_answer(job) for job in sync_jobs]
        return jsonify({"total": total, "limit": limit, "offset": offset, "results": results}), 200

    finally:
        db_session.remove()


def _inventory_syncing_sellers() -> Sellers:
    """Every active seller whose configured ad server syncs inventory, and every one refused.

    The factory's one cross-tenant selection (``seller_ad_servers_doing``); a refused seller is
    listed with its code where the lists show it, under the names its list gives every row.
    """
    return seller_ad_servers_doing(lambda capabilities: capabilities.supports_inventory_sync)


@sync_api.route("/tenants", methods=["GET"])
@require_sync_api_key
def list_tenants() -> tuple[Response, int]:
    """List every tenant whose ad server syncs inventory, and every one whose ad server is refused."""
    try:
        db_session.remove()  # Start fresh

        sellers = _inventory_syncing_sellers()
        tenants = TenantLookupRepository(db_session()).find_by_ids(seller.tenant_id for seller in sellers.serving)
        results: list[dict[str, Any]] = []
        for seller in sellers.serving:
            settings = seller.account.settings
            last_sync = SyncJobRepository(db_session(), seller.tenant_id).last_completed()
            results.append(
                {
                    "tenant_id": seller.tenant_id,
                    "name": seller.tenant_name,
                    "subdomain": tenants[seller.tenant_id].subdomain,
                    # Every listed tenant is listed through its adapter_config record.
                    "has_adapter_config": True,
                    "last_sync": (
                        {
                            "sync_id": last_sync.sync_id,
                            "completed_at": last_sync.completed_at.isoformat() if last_sync.completed_at else None,
                            "summary": json.loads(last_sync.summary) if last_sync.summary else None,
                        }
                        if last_sync
                        else None
                    ),
                    # This API's field, for a GAM tenant's network
                    "gam_network_code": settings.network_code if isinstance(settings, gam.Settings) else None,
                }
            )
        # A refused seller cannot be synced, so it is listed with its code and nothing in its place.
        results.extend(
            {"tenant_id": seller.tenant_id, "name": seller.tenant_name, "error_code": seller.code}
            for seller in sellers.refused
        )

        return jsonify({"total": len(results), "tenants": results}), 200

    finally:
        db_session.remove()


@sync_api.route("/stats", methods=["GET"])
@require_sync_api_key
def get_sync_stats() -> tuple[Response, int]:
    """Get overall sync statistics across all tenants."""
    try:
        db_session.remove()  # Start fresh

        # Get stats for the last 24 hours
        since = datetime.now(UTC).replace(hour=0, minute=0, second=0)

        # Count by status
        status_counts: dict[str, Any] = {}
        for status in ["pending", "running", "completed", "failed"]:
            count_stmt = (
                select(func.count()).select_from(SyncJob).where(SyncJob.status == status, SyncJob.started_at >= since)
            )
            count = db_session.scalar(count_stmt)
            status_counts[status] = count

        # Get recent failures
        failures_stmt = (
            select(SyncJob)
            .where(SyncJob.status == "failed", SyncJob.started_at >= since)
            .order_by(SyncJob.started_at.desc())
            .limit(5)
        )
        recent_failures = db_session.scalars(failures_stmt).all()

        failures: list[dict[str, Any]] = []
        for job in recent_failures:
            failures.append(
                {
                    "sync_id": job.sync_id,
                    "tenant_id": job.tenant_id,
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "error": job.error_message,
                }
            )

        # Get tenants that haven't synced recently
        sellers = _inventory_syncing_sellers()
        stale_tenants: list[dict[str, Any]] = []
        for seller in sellers.serving:
            last_sync = SyncJobRepository(db_session(), seller.tenant_id).last_completed()

            # Check if tenant needs sync (no sync or last sync > 1 day old)
            needs_sync = False
            if not last_sync:
                needs_sync = True
            elif last_sync.completed_at:
                # Type narrowing: completed_at is datetime (not None) within this block
                days_since_sync = (datetime.now(UTC) - last_sync.completed_at).days
                needs_sync = days_since_sync > 1

            if needs_sync:
                stale_tenants.append(
                    {
                        "tenant_id": seller.tenant_id,
                        "tenant_name": seller.tenant_name,
                        "last_sync": (
                            last_sync.completed_at.isoformat() if (last_sync and last_sync.completed_at) else None
                        ),
                    }
                )
        # Refused: it cannot sync at all, so it is listed with its code and no sync.
        stale_tenants.extend(
            {
                "tenant_id": seller.tenant_id,
                "tenant_name": seller.tenant_name,
                "last_sync": None,
                "error_code": seller.code,
            }
            for seller in sellers.refused
        )

        return (
            jsonify(
                {
                    "status_counts": status_counts,
                    "recent_failures": failures,
                    "stale_tenants": stale_tenants,
                    "since": since.isoformat(),
                }
            ),
            200,
        )

    finally:
        db_session.remove()


@sync_api.route("/tenant/<tenant_id>/orders/sync", methods=["POST"])
@require_sync_api_key
def sync_tenant_orders(tenant_id: str) -> tuple[Response, int]:
    """Trigger orders and line items sync for a tenant."""
    db_session.remove()  # Clean start
    try:
        # Get tenant and adapter config
        tenant_stmt = select(Tenant).filter_by(tenant_id=tenant_id)
        tenant = db_session.scalars(tenant_stmt).first()
        if not tenant:
            return jsonify({"error": "Tenant not found"}), 404

        from src.adapters.gam.client import GAMClientManager
        from src.services.gam_orders_service import GAMOrdersService

        client_manager = GAMClientManager.for_seller(tenant_id)

        # A failure marks the job failed and raises SyncFailed, which the admin error
        # handler answers with the text the job stores.
        answer = GAMOrdersService(db_session()).sync_tenant_orders_as_job(
            tenant_id, client_manager, triggered_by="api", triggered_by_id="tenant_management_api"
        )
        return jsonify(answer), 200

    finally:
        db_session.remove()


@sync_api.route("/tenant/<tenant_id>/orders", methods=["GET"])
@require_sync_api_key
def get_tenant_orders(tenant_id: str) -> tuple[Response, int]:
    """Get orders for a tenant."""
    try:
        db_session.remove()  # Start fresh

        from src.services.gam_orders_service import GAMOrdersService

        # Validate tenant_id
        if not tenant_id or len(tenant_id) > 50:
            return jsonify({"error": "Invalid tenant_id"}), 400

        # Parse and validate filters from query params
        filters = {}

        status = request.args.get("status")
        if status:
            # Validate status is one of allowed values
            valid_statuses = ["DRAFT", "PENDING_APPROVAL", "APPROVED", "PAUSED", "CANCELED", "DELETED"]
            if status not in valid_statuses:
                return jsonify({"error": f"Invalid status. Must be one of: {', '.join(valid_statuses)}"}), 400
            filters["status"] = status

        advertiser_id = request.args.get("advertiser_id")
        if advertiser_id:
            # Validate advertiser_id format (alphanumeric)
            if not advertiser_id.isalnum() or len(advertiser_id) > 50:
                return jsonify({"error": "Invalid advertiser_id"}), 400
            filters["advertiser_id"] = advertiser_id

        search = request.args.get("search")
        if search:
            # Limit search string length for safety
            if len(search) > 200:
                return jsonify({"error": "Search string too long (max 200 characters)"}), 400
            filters["search"] = search

        has_line_items = request.args.get("has_line_items")
        if has_line_items:
            # Validate boolean string
            if has_line_items not in ["true", "false"]:
                return jsonify({"error": 'has_line_items must be "true" or "false"'}), 400
            filters["has_line_items"] = has_line_items

        service = GAMOrdersService(db_session())
        orders = service.get_orders(tenant_id, filters)

        return jsonify({"total": len(orders), "orders": orders}), 200

    finally:
        db_session.remove()


@sync_api.route("/tenant/<tenant_id>/orders/<order_id>", methods=["GET"])
@require_sync_api_key
def get_order_details(tenant_id: str, order_id: str) -> tuple[Response, int]:
    """Get detailed information about an order including line items."""
    try:
        db_session.remove()  # Start fresh

        # Validate inputs
        if not tenant_id or len(tenant_id) > 50:
            return jsonify({"error": "Invalid tenant_id"}), 400
        if not order_id or len(order_id) > 50:
            return jsonify({"error": "Invalid order_id"}), 400

        from src.services.gam_orders_service import GAMOrdersService

        service = GAMOrdersService(db_session())
        order_details = service.get_order_details(tenant_id, order_id)

        if not order_details:
            return jsonify({"error": "Order not found"}), 404

        return jsonify(order_details), 200

    finally:
        db_session.remove()


@sync_api.route("/tenant/<tenant_id>/line-items", methods=["GET"])
@require_sync_api_key
def get_tenant_line_items(tenant_id: str) -> tuple[Response, int]:
    """Get line items for a tenant."""
    try:
        db_session.remove()  # Start fresh

        from src.services.gam_orders_service import GAMOrdersService

        # Parse filters from query params
        filters = {}
        if request.args.get("status"):
            filters["status"] = request.args.get("status")
        if request.args.get("line_item_type"):
            filters["line_item_type"] = request.args.get("line_item_type")
        if request.args.get("search"):
            filters["search"] = request.args.get("search")

        order_id = request.args.get("order_id")

        service = GAMOrdersService(db_session())
        line_items = service.get_line_items(tenant_id, order_id, filters)

        return jsonify({"total": len(line_items), "line_items": line_items}), 200

    finally:
        db_session.remove()


def mint_tenant_management_api_key() -> str:
    """Mint the sync API key and return it ONCE. Rotates any key already in place.

    The database keeps ``sha256`` of the key and a display prefix, never the key, so
    there is no "return the existing one" branch to have: a key already issued cannot
    be recovered. ``tenant_management_api_key_prefix()`` is how a caller checks whether
    one exists before rotating it out from under whoever holds it.
    """
    return mint_stored_api_key(SYNC_API_CONFIG_KEY, "Tenant management API key for programmatic access")


def tenant_management_api_key_prefix() -> str | None:
    """The display head of the sync API key already in place, or None when there is none."""
    return api_key_prefix(SYNC_API_CONFIG_KEY)
