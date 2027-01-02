"""Creative formats management blueprint for admin UI."""

import asyncio
import contextlib
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from adcp.types import (
    CreativeAction,
)
from adcp.webhooks import GeneratedTaskStatus

from src.core.database.models import Creative
from src.core.database.repositories.creative import CreativeRepository
from src.core.exceptions import AdCPValidationError
from src.core.schemas import CreativeFormatIdentity
from src.core.schemas.creative import SyncCreativeResult, SyncCreativesResponse
from src.core.validation_helpers import run_async_in_sync_context
from src.core.webhooks.delivery import WebhookTaskContext
from src.core.webhooks.registration import accept_push_notification_config, stored_registration_fields
from src.services.ai.factory import AIProviderError, tenant_ai_enabled
from src.services.protocol_webhook_service import get_protocol_webhook_service

# TODO: Missing module - these functions need to be implemented
# from creative_formats import discover_creative_formats_from_url, parse_creative_spec


# Placeholder implementations for missing functions
def parse_creative_spec(url):
    """Parse creative specification from URL - placeholder implementation."""
    return {"success": False, "error": "Creative format parsing not yet implemented", "url": url}


def discover_creative_formats_from_url(url):
    """Discover creative formats from URL - placeholder implementation."""
    return []


from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from src.admin.form_validation import json_object_body
from src.admin.utils import describe_approval_error, require_tenant_access
from src.admin.utils.audit_decorator import log_admin_action
from src.core.database.repositories.uow import AdminCreativeUoW
from src.core.operator_errors import StateConflict, best_effort, safe_error_message
from src.core.tools.media_buy_create import execute_approved_media_buy, push_creative_to_existing_buy

# Note: CreativeFormat table was dropped in migration f2addf453200
# All format-related routes have been removed

logger = logging.getLogger(__name__)


class AIReviewUnavailable(StateConflict):
    """The AI review gave no verdict; its details say why (AI not configured, no criteria, a logged failure)."""

    MESSAGE = "The AI review did not run; the creative needs a manual review"


# Buy statuses where the order is live in the ad server (retroactive creative push, #1038).
# pending_start is booked and has not started: a change approved now reaches GAM before it serves.
_LIVE_BUY_STATUSES: frozenset[str] = frozenset({"active", "scheduled", "paused", "pending_start"})

# Create Blueprint
creatives_bp = Blueprint("creatives", __name__)

# Global ThreadPoolExecutor for async AI review (managed lifecycle)
_ai_review_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ai_review_")
_ai_review_tasks: dict[str, Any] = {}  # task_id -> Future mapping
_ai_review_lock = threading.Lock()  # Protect _ai_review_tasks dict


def _cleanup_completed_tasks():
    """Clean up completed tasks older than 1 hour."""
    import time

    now = time.time()
    with _ai_review_lock:
        completed_tasks = []
        for task_id, task_info in _ai_review_tasks.items():
            if task_info["future"].done() and (now - task_info["created_at"]) > 3600:
                completed_tasks.append(task_id)
        for task_id in completed_tasks:
            del _ai_review_tasks[task_id]
            logger.debug(f"Cleaned up completed AI review task: {task_id}")


async def _deliver_sync_creatives_webhook(
    *,
    reviewed_count: int,
    complete_result: SyncCreativesResponse,
    push_notification_config,
    step_tool_name: str | None,
    step_step_id: str,
    step_request_data: dict,
    tenant_id: str,
    principal_id: str | None,
    # `Any`, not `str | None`: this is the ORM row's attribute, read before the
    # UoW closed, and the repository hands it back untyped. Narrowing it here
    # would invent a type the caller does not have and trip the
    # check-untyped-defs ratchet (#1611).
    step_context_id: Any,
) -> bool:
    """Build the protocol-shaped payload and push it to the buyer.

    This is the second half of :func:`_call_webhook_for_creative_status`, split out
    so that function stays under the ADR-009 complexity ratchet (#1610). The split is on
    the UoW boundary: everything here runs AFTER the UoW closes, which is why it takes the
    step's attributes as plain values rather than the ORM row (a detached row would raise on
    attribute access).

    Returns:
        True if the buyer's endpoint took the notification, False if the send failed.
    """
    service = get_protocol_webhook_service()
    # The payload is not built here: notify() builds the one envelope, and it takes a
    # typed context whose fields have to be named.
    #
    # tenant_id and principal_id are the two a hand-built metadata dict drops. Both are
    # in scope -- the caller raises without tenant_id, and the creative row carries
    # principal_id -- and without them records_delivery_log is False, so an
    # admin-originated delivery writes no webhook_delivery_log row and says nothing
    # about it.
    #
    # A send that raises reaches the caller's best_effort block, which logs it.
    delivered = await service.notify(
        push_notification_config,
        task=WebhookTaskContext(
            task_id=step_step_id,
            task_type=step_tool_name,
            tenant_id=tenant_id,
            principal_id=principal_id,
            media_buy_id=None,
            sequence_number=1,
            notification_type=None,
        ),
        status=GeneratedTaskStatus.completed,
        result=complete_result,
    )

    if delivered:
        logger.info(
            f"Successfully sent protocol webhook for sync_creatives task {step_step_id} "
            f"with {reviewed_count} reviewed creatives"
        )

    return delivered


async def _call_webhook_for_creative_status(
    creative_id,
    tenant_id: str,
    principal_id: str,
    account_id: str,
):
    """Send protocol-level push notification for creative status update.

    Creates its own database session via UoW (read-only — no writes needed).
    Checks if all creatives in the sync_creatives task have been reviewed.
    Only fires the webhook when ALL creatives have been reviewed (approved or rejected).

    Returns:
        bool: True if webhook delivered successfully, False otherwise (or if no config found)
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for _call_webhook_for_creative_status")

    from src.core.schemas import CreativeStatusEnum

    # A post-commit notice: the review it reports is already committed, so a failure here is
    # logged and the caller carries on.
    with best_effort(f"Failed to send the protocol webhook for creative {creative_id}"):
        with AdminCreativeUoW(tenant_id) as uow:
            assert uow.workflows is not None
            assert uow.creatives is not None
            mapping = uow.workflows.get_latest_mapping_for_creative(creative_id, principal_id, account_id=account_id)

            if not mapping:
                logger.debug(f"No workflow mapping found for creative {creative_id}; skipping webhook notification")
                return False

            step = uow.workflows.get_step_by_id(mapping.step_id)
            if not step or not step.request_data:
                logger.debug(
                    f"Workflow step missing or has no request_data for creative {creative_id}; skipping webhook notification"
                )
                return False

            # Get ALL creatives associated with this workflow step
            all_mappings = [m for m in uow.workflows.get_mappings_for_step(step.step_id) if m.object_type == "creative"]

            if not all_mappings:
                logger.debug(f"No creative mappings found for workflow step {step.step_id}")
                return False

            # Get creative statuses for all creatives in this task
            creative_ids = [m.object_id for m in all_mappings]
            # The step's creatives are the ones one sync named, so they are in the reviewed
            # creative's library: its principal's, on its account.
            all_creatives = uow.creatives.get_by_ids(creative_ids, principal_id, account_id=account_id)

            # Check if ANY creative is still pending review
            pending_count = sum(1 for c in all_creatives if c.status == CreativeStatusEnum.pending_review.value)

            if pending_count > 0:
                logger.info(
                    f"Creative {creative_id} reviewed, but {pending_count}/{len(all_creatives)} "
                    f"creatives still pending in task {step.step_id}; not firing webhook yet"
                )
                return False

            # ALL creatives have been reviewed! Build complete result for webhook
            logger.info(f"All {len(all_creatives)} creatives in task {step.step_id} have been reviewed; firing webhook")

            # Build SyncCreativesResponse with all creative results

            creatives: list[SyncCreativeResult] = [
                SyncCreativeResult(
                    creative_id=c.creative_id,
                    platform_id="",  # we need to populate this. Currently not storing any internal id of our own per creative
                    action=CreativeAction.failed if c.status != "approved" else CreativeAction.created,
                    errors=[c.data.get("rejection_reason")] if c.data and c.data.get("rejection_reason") else [],
                )
                for c in all_creatives
            ]

            complete_result = SyncCreativesResponse(creatives=creatives, dry_run=False)

            # The push-notification config is not stored when the creative is
            # created, so the target comes from the step's request data. It is built
            # by the GATE, not here: send_notification takes DeliverableWebhookTarget,
            # which ValidatedWebhookRegistration satisfies — the same migration made on the A2A
            # path when it deleted the detached row fabricated "purely to type-check"
            # (#1802). Nothing on this path is persisted, so no scope ids are
            # needed and none are invented.
            #
            # This retires a schemes[0] read. The pinned AuthenticationScheme permits
            # AT MOST ONE scheme, so a two-scheme document must be REFUSED; taking the
            # first silently delivered under a scheme the buyer did not solely request.
            # The gate owns that rule.
            #
            # The field set is DERIVED from the pinned config by
            # stored_registration_fields, which also owns the truthy-only rule this
            # site used to spell inline (an empty authentication block keeps meaning
            # "no authentication" and keeps delivering unsigned).
            #
            # It used to list `url` and `authentication` and nothing else -- the same
            # two of the pinned schema's four fields the delivery-report scheduler
            # listed -- so a stashed `operation_id` was dropped on every read and
            # build_webhook_envelope then refused the delivery: the seller MUST echo
            # it, it is REQUIRED on core/mcp-webhook-payload.json, and webhooks.mdx
            # :143 forbids recovering it from the URL.
            cfg_dict = step.request_data.get("push_notification_config") or {}
            url = cfg_dict.get("url")
            if not url:
                logger.error(f"No push notification URL present for creative {creative_id}")
                return False

            registration_config = stored_registration_fields(cfg_dict)

            try:
                push_notification_config = accept_push_notification_config(
                    registration_config, field_prefix="push_notification_config"
                )
            except AdCPValidationError as exc:
                # A workflow-completion path, outside any request context: a refusal is
                # a logged non-delivery, not an exception that breaks the sync.
                logger.error(
                    "Refusing to send completion webhook for creative %r: its push_notification_config is invalid (%s)",
                    creative_id,
                    exc,
                )
                return False

            # Extract step attributes before UoW closes (avoid DetachedInstanceError)
            step_tool_name = step.tool_name
            step_step_id = step.step_id
            step_request_data = step.request_data
            step_context_id = step.context_id
            # Read INSIDE the UoW, like every other attribute here: the row is
            # detached once the session closes. This is the identifier that never
            # reached the delivery, which is why admin-originated sends wrote no
            # webhook_delivery_log row (salesagent-pldmk.39).
            step_principal_id = next((c.principal_id for c in all_creatives if c.principal_id), None)

        # --- Session closed here; webhook delivery is outside the transaction ---

        return await _deliver_sync_creatives_webhook(
            reviewed_count=len(all_creatives),
            complete_result=complete_result,
            push_notification_config=push_notification_config,
            step_tool_name=step_tool_name,
            step_step_id=step_step_id,
            step_request_data=step_request_data,
            step_context_id=step_context_id,
            tenant_id=tenant_id,
            principal_id=step_principal_id,
        )
    return False


@creatives_bp.route("/", methods=["GET"])
@require_tenant_access()
def index(tenant_id, **kwargs):
    """Redirect to unified creative management page."""
    return redirect(url_for("creatives.review_creatives", tenant_id=tenant_id))


@creatives_bp.route("/review", methods=["GET"])
@require_tenant_access()
def review_creatives(tenant_id, **kwargs):
    """Unified creative management: view, review, and manage all creatives."""
    with AdminCreativeUoW(tenant_id) as uow:
        assert uow.creatives is not None
        assert uow.assignments is not None
        assert uow.media_buys is not None
        assert uow.products is not None
        assert uow.tenant_config is not None

        # Get tenant
        tenant = uow.tenant_config.get_tenant()
        if not tenant:
            return "Tenant not found", 404

        # Get all creatives ordered by status (pending first) then date
        creatives = uow.creatives.admin_list_all()

        # Build creative data with context
        creative_list = []
        for creative in creatives:
            # Get principal name
            principal_name = uow.creatives.get_principal_name(creative.principal_id)

            # Get all media buy assignments for this creative
            assignments = uow.assignments.get_by_creative(creative)

            # Get media buy details for each assignment
            media_buys = []
            for assignment in assignments:
                media_buy = uow.media_buys.get_by_id(assignment.media_buy_id)
                if media_buy:
                    media_buys.append(
                        {
                            "media_buy_id": media_buy.media_buy_id,
                            "order_name": media_buy.order_name,
                            "package_id": assignment.package_id,
                            "status": media_buy.status,
                            "start_date": media_buy.start_date,
                            "end_date": media_buy.end_date,
                        }
                    )

            # Get promoted offering from first media buy (if any)
            promoted_offering = None
            if media_buys and media_buys[0]:
                first_buy = uow.media_buys.get_by_id(media_buys[0]["media_buy_id"])
                if first_buy and first_buy.raw_request:
                    packages = first_buy.raw_request.get("packages", [])
                    if packages:
                        product_id = packages[0].get("product_id")
                        if product_id:
                            product = uow.products.get_by_id(product_id)
                            if product:
                                promoted_offering = product.name

            creative_list.append(
                {
                    "creative_id": creative.creative_id,
                    "name": creative.name,
                    # The identity as an operator reads it: the id the buyer asserted when
                    # the row has one, else the canonical kind. Through the ONE row reader,
                    # so this page cannot disagree with the buyer-facing one about what
                    # format a creative is.
                    "format": CreativeFormatIdentity.from_row(creative).label,
                    "status": creative.status,
                    "principal_name": principal_name,
                    "principal_id": creative.principal_id,
                    "account_id": creative.account_id,
                    # The key part of this creative's review routes (approve, reject, ai-review).
                    "review_path": _review_path(creative),
                    "group_id": creative.group_id,
                    "data": creative.data,
                    "created_at": creative.created_at,
                    "approved_at": creative.approved_at,
                    "approved_by": creative.approved_by,
                    "media_buys": media_buys,
                    "assignment_count": len(media_buys),
                    "promoted_offering": promoted_offering,
                }
            )

        # Extract tenant attributes before UoW closes (avoid DetachedInstanceError)
        tenant_name = tenant.name
        # The same two conditions `_perform_ai_review` gates on, in the same order.
        has_ai_review = bool(tenant_ai_enabled(tenant) and tenant.creative_review_criteria)
        approval_mode = tenant.approval_mode

    return render_template(
        "creative_management.html",
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        creatives=creative_list,
        has_ai_review=has_ai_review,
        approval_mode=approval_mode,
    )


@creatives_bp.route("/list", methods=["GET"])
@require_tenant_access()
def list_creatives(tenant_id, **kwargs):
    """Redirect to unified creative management page."""
    return redirect(url_for("creatives.review_creatives", tenant_id=tenant_id))


# There is no AI creative-format page: creative_format_ai.html was never written, so a route
# rendering it can only raise TemplateNotFound. The `analyze` endpoint below — the AI backend
# such a page would post to — works and is left in place; whether the feature gets a front
# end is a product decision rather than a cleanup.


@creatives_bp.route("/analyze", methods=["POST"])
@log_admin_action("analyze")
@require_tenant_access()
def analyze(tenant_id, **kwargs):
    """Analyze creative format with AI."""
    url = request.form.get("url", "").strip()
    if not url:
        return jsonify({"error": "URL is required"}), 400

    # Use the creative format parser
    result = parse_creative_spec(url)

    if result.get("error"):
        return jsonify({"error": result["error"]}), 400

    return jsonify(result)


def _create_human_review_record(
    creative_repo: CreativeRepository,
    creative: Creative,
    *,
    reviewer_email: str,
    reason: str,
    is_override: bool,
    final_decision: str,
):
    """Create and add a human CreativeReview record of *creative* via the repository, on its whole key."""
    from src.core.database.models import CreativeReview

    review_id = f"review_{uuid.uuid4().hex[:12]}"
    human_review = CreativeReview(
        review_id=review_id,
        creative_id=creative.creative_id,
        tenant_id=creative.tenant_id,
        principal_id=creative.principal_id,
        account_id=creative.account_id,
        reviewed_at=datetime.now(UTC),
        review_type="human",
        reviewer_email=reviewer_email,
        ai_decision=None,
        confidence_score=None,
        policy_triggered=None,
        reason=reason,
        recommendations=None,
        human_override=is_override,
        final_decision=final_decision,
    )
    creative_repo.create_review(human_review)
    return human_review


def _send_post_commit_side_effects(
    *,
    webhook_data: dict[str, Any],
    slack_data: dict[str, Any],
    audit_data: dict[str, Any],
    operation: str,
    tenant_id: str,
    actor: str,
):
    """Execute post-commit side effects: webhook, Slack notification, audit log.

    All calls are best-effort — failures are logged but do not propagate.

    Args:
        webhook_data: Dict with the creative's key (creative_id, tenant_id, principal_id, account_id) for the webhook call.
        slack_data: Dict with slack_webhook_url and message.
        audit_data: Dict with details for audit logging.
        operation: Audit operation name (e.g. "approve_creative").
        tenant_id: Tenant scope for audit logger.
        actor: The user who performed the action (for audit principal_name/id).
    """
    from src.core.audit_logger import AuditLogger

    # Send webhook
    if webhook_data:
        asyncio.run(
            _call_webhook_for_creative_status(
                creative_id=webhook_data["creative_id"],
                tenant_id=webhook_data["tenant_id"],
                principal_id=webhook_data["principal_id"],
                account_id=webhook_data["account_id"],
            )
        )

    # Send Slack notification
    if slack_data:
        with best_effort(f"Failed to send the Slack notification for {operation}"):
            from src.services.slack_notifier import get_slack_notifier

            tenant_config = {"features": {"slack_webhook_url": slack_data["slack_webhook_url"]}}
            notifier = get_slack_notifier(tenant_config)
            notifier.send_message(slack_data["message"])

    # Log audit trail
    if audit_data:
        audit_logger = AuditLogger(adapter_name="AdminUI", tenant_id=tenant_id)
        audit_logger.log_operation(
            operation=operation,
            principal_name=actor,
            principal_id=actor,
            adapter_id="admin_ui",
            success=True,
            details=audit_data,
            tenant_id=tenant_id,
        )


#: A creative's key, in an operator route's path: the principal and the account it is bound to,
#: then its id. The id alone names one creative per library, and a tenant holds many libraries.
_CREATIVE_KEY_PATH = "/review/<principal_id>/<account_id>/<creative_id>"


def _review_path(creative: Creative) -> str:
    """The key part of *creative*'s operator review routes, each component URL-quoted."""
    return "/".join(quote(part, safe="") for part in (creative.principal_id, creative.account_id, creative.creative_id))


@creatives_bp.route(f"{_CREATIVE_KEY_PATH}/approve", methods=["POST"])
@log_admin_action("approve_creative")
@require_tenant_access()
def approve_creative(tenant_id, principal_id, account_id, creative_id, **kwargs):
    """Approve a creative."""
    data = json_object_body()
    approved_by = data.get("approved_by", "admin")

    # Collect data needed for post-commit side effects
    webhook_data: dict[str, Any] = {}
    slack_data: dict[str, Any] = {}
    audit_data: dict[str, Any] = {}
    media_buy_actions: list[dict[str, Any]] = []
    push_warnings: list[str] = []

    with AdminCreativeUoW(tenant_id) as uow:
        assert uow.creatives is not None
        assert uow.assignments is not None
        assert uow.media_buys is not None
        assert uow.tenant_config is not None

        creative = uow.creatives.require(uow.creatives.get_by_id, creative_id, principal_id, account_id=account_id)

        # Check if there was a prior AI review that disagreed
        prior_ai_review = uow.creatives.get_prior_ai_review(creative)

        # Check if this is a human override (AI recommended reject, human approved)
        is_override = bool(prior_ai_review and prior_ai_review.ai_decision in ["rejected", "reject"])

        _create_human_review_record(
            uow.creatives,
            creative,
            reviewer_email=approved_by,
            reason="Human approval",
            is_override=is_override,
            final_decision="approved",
        )

        # Update creative status
        creative.status = "approved"
        creative.approved_at = datetime.now(UTC)
        creative.approved_by = approved_by

        # Collect webhook data for post-commit
        webhook_data = {
            "creative_id": creative_id,
            "tenant_id": tenant_id,
            "principal_id": principal_id,
            "account_id": account_id,
        }

        # Collect Slack data for post-commit
        format_label = CreativeFormatIdentity.from_row(creative).label
        tenant = uow.tenant_config.get_tenant()
        if tenant and tenant.slack_webhook_url:
            principal_name = uow.creatives.get_principal_name(creative.principal_id)

            slack_data = {
                "slack_webhook_url": tenant.slack_webhook_url,
                "message": f"\u2705 Creative approved: {creative.name} ({format_label}) from {principal_name}",
            }

        # Collect audit data for post-commit
        audit_data = {
            "creative_id": creative_id,
            "creative_name": creative.name,
            "format": format_label,
            "principal_id": creative.principal_id,
            "human_override": is_override,
        }

        # Check if this creative approval unblocks any media buys
        assignments = uow.assignments.get_by_creative(creative)
        # Snapshot IDs as plain strings — ORM objects expire on session close (#1038).
        # Each buy once: a creative assigned to two packages of a buy has two assignments,
        # and the buy is executed, or the creative pushed to it, once with both packages.
        assignment_buy_ids = list(dict.fromkeys(a.media_buy_id for a in assignments))

        logger.info(
            f"[CREATIVE APPROVAL] Creative {creative_id} approved, checking {len(assignments)} media buy assignments"
        )

        # Snapshot buy statuses here to avoid a second UoW after commit
        assignment_buy_statuses: dict[str, str] = {}
        for media_buy_id in assignment_buy_ids:
            media_buy = uow.media_buys.get_by_id(media_buy_id)

            if not media_buy:
                continue

            assignment_buy_statuses[media_buy_id] = media_buy.status
            logger.info(f"[CREATIVE APPROVAL] Media buy {media_buy_id} status: {media_buy.status}")

            if media_buy.status in {"pending_creatives", "draft"}:
                # The same gate the writer applies, asked once. Open-coding it here
                # meant the route evaluated it, decided to call execute, and the
                # callee then evaluated it again in the same request.
                unapproved_creatives = uow.assignments.unapproved_creative_ids(media_buy_id)

                logger.info(
                    f"[CREATIVE APPROVAL] Media buy {media_buy_id} has {len(unapproved_creatives)} unapproved creatives remaining"
                )

                if not unapproved_creatives:
                    media_buy_actions.append({"media_buy_id": media_buy_id})
                else:
                    logger.info(
                        f"[CREATIVE APPROVAL] Media buy {media_buy_id} still waiting for {len(unapproved_creatives)} creatives: {unapproved_creatives}"
                    )

        # UoW auto-commits here

    # --- Post-commit side effects (outside transaction) ---
    _send_post_commit_side_effects(
        webhook_data=webhook_data,
        slack_data=slack_data,
        audit_data=audit_data,
        operation="approve_creative",
        tenant_id=tenant_id,
        actor=approved_by,
    )

    # Execute adapter creation for unblocked media buys
    for action in media_buy_actions:
        logger.info(
            f"[CREATIVE APPROVAL] All creatives approved for media buy {action['media_buy_id']}, executing adapter creation"
        )

        approval = execute_approved_media_buy(
            action["media_buy_id"],
            tenant_id,
            approved_by="system",
            approved_at=datetime.now(UTC),
        )

        if approval.ok:
            # No post-execute read or write here. The callee resolved the flight
            # window and committed it in the same write that bumped the revision;
            # this route only reports what it was told.
            logger.info(
                f"[CREATIVE APPROVAL] Media buy {action['media_buy_id']} created in adapter -> {approval.status}"
            )
        else:
            logger.error(
                f"[CREATIVE APPROVAL] Adapter creation failed for {action['media_buy_id']}: "
                f"{describe_approval_error(approval.error)}"
            )

    # Retroactive push for already-live buys (#1038):
    # Buys in pending_creatives/draft were handled above. For buys that are
    # live in the ad server, push this newly-approved creative to the line item.

    # Use the status snapshot from the first loop — no need for a second UoW
    buys_to_push = [
        buy_id for buy_id in assignment_buy_ids if assignment_buy_statuses.get(buy_id) in _LIVE_BUY_STATUSES
    ]

    for buy_id in buys_to_push:
        logger.info(f"[CREATIVE APPROVAL] Retroactive push: creative {creative_id} → live buy {buy_id}")
        push_failure = push_creative_to_existing_buy(
            identity=None,  # The seller's approval, not a buyer's request.
            creative_id=creative_id,
            media_buy_id=buy_id,
            tenant_id=tenant_id,
        )
        if push_failure is not None:
            logger.error(
                f"[CREATIVE APPROVAL] Retroactive push failed for creative {creative_id} → buy {buy_id}: "
                f"{push_failure.reason}"
            )
            # The seller's one answer for a push it triggered: which creative was not
            # pushed, and the code of the typed refusal when there is one (a size its
            # product's option does not accept, say). The reason text stays in the log.
            if push_failure.error is not None:
                push_warnings.append(
                    f"Creative {creative_id} was not pushed to buy {buy_id}: {push_failure.error.error_code}"
                )
            else:
                push_warnings.append(f"Creative push to buy {buy_id} failed — see server logs for details")

    response_body: dict[str, Any] = {"success": True, "status": "approved"}
    if push_warnings:
        response_body["warnings"] = push_warnings
    return jsonify(response_body)


@creatives_bp.route(f"{_CREATIVE_KEY_PATH}/reject", methods=["POST"])
@log_admin_action("reject_creative")
@require_tenant_access()
def reject_creative(tenant_id, principal_id, account_id, creative_id, **kwargs):
    """Reject a creative with comments."""
    data = json_object_body()
    rejected_by = data.get("rejected_by", "admin")
    rejection_reason = data.get("rejection_reason", "")

    if not rejection_reason:
        return jsonify({"error": "Rejection reason is required"}), 400

    # Collect data for post-commit side effects
    webhook_data: dict[str, Any] = {}
    slack_data: dict[str, Any] = {}
    audit_data: dict[str, Any] = {}

    with AdminCreativeUoW(tenant_id) as uow:
        assert uow.creatives is not None
        assert uow.tenant_config is not None

        creative = uow.creatives.get_by_id(creative_id, principal_id, account_id=account_id)

        if not creative:
            return jsonify({"error": "Creative not found"}), 404

        # Check if there was a prior AI review that disagreed
        prior_ai_review = uow.creatives.get_prior_ai_review(creative)

        # Check if this is a human override (AI recommended approve, human rejected)
        is_override = bool(prior_ai_review and prior_ai_review.ai_decision in ["approved", "approve"])

        _create_human_review_record(
            uow.creatives,
            creative,
            reviewer_email=rejected_by,
            reason=rejection_reason,
            is_override=is_override,
            final_decision="rejected",
        )

        # Update creative status
        creative.status = "rejected"
        creative.approved_at = datetime.now(UTC)
        creative.approved_by = rejected_by

        # Store rejection reason in data field
        if not creative.data:
            creative.data = {}
        creative.data["rejection_reason"] = rejection_reason
        creative.data["rejected_at"] = datetime.now(UTC).isoformat()

        # Flag JSONB field as modified
        uow.creatives.update_data(creative, creative.data)

        # Collect webhook data for post-commit
        webhook_data = {
            "creative_id": creative_id,
            "tenant_id": tenant_id,
            "principal_id": principal_id,
            "account_id": account_id,
        }

        # Collect Slack data for post-commit
        format_label = CreativeFormatIdentity.from_row(creative).label
        tenant = uow.tenant_config.get_tenant()
        if tenant and tenant.slack_webhook_url:
            principal_name = uow.creatives.get_principal_name(creative.principal_id)

            slack_data = {
                "slack_webhook_url": tenant.slack_webhook_url,
                "message": f"\u274c Creative rejected: {creative.name} ({format_label}) from {principal_name}\nReason: {rejection_reason}",
            }

        # Collect audit data for post-commit
        audit_data = {
            "creative_id": creative_id,
            "creative_name": creative.name,
            "format": format_label,
            "principal_id": creative.principal_id,
            "rejection_reason": rejection_reason,
            "human_override": is_override,
        }

        # UoW auto-commits here

    # --- Post-commit side effects (outside transaction) ---
    _send_post_commit_side_effects(
        webhook_data=webhook_data,
        slack_data=slack_data,
        audit_data=audit_data,
        operation="reject_creative",
        tenant_id=tenant_id,
        actor=rejected_by,
    )

    return jsonify({"success": True, "status": "rejected"})


def _ai_review_creative(
    creative_id: str,
    tenant_id: str,
    principal_id: str,
    account_id: str,
    webhook_url: str | None = None,
    slack_webhook_url: str | None = None,
    principal_name: str | None = None,
):
    """Background task to review creative with AI (thread-safe).

    This function runs in a background thread and:
    1. Creates its own database session via UoW (thread-safe)
    2. Calls _ai_review_creative_impl() for the actual review
    3. Updates creative status in database
    4. Sends Slack notification if configured
    5. Calls webhook if configured

    Args:
        creative_id: Creative to review
        tenant_id: Tenant ID
        principal_id: The creative's principal
        account_id: The creative's account. With the principal, it names the one creative the
            sync queued: another library may hold a creative with the same id.
        webhook_url: Optional webhook to call on completion
        slack_webhook_url: Optional Slack webhook for notifications
        principal_name: Principal name for Slack notification
    """
    logger.info(f"[AI Review Async] Starting background review for creative {creative_id}")

    # Collect data for post-commit side effects
    slack_notification_data: dict[str, Any] = {}
    should_call_webhook = False
    creative_format_str = ""

    # This runs on a pool worker whose Future nobody reads, so a failure that escaped would
    # vanish: best_effort logs it, and the creative is then marked as failed review below.
    # Only the verdict's own unit of work is inside, so a failure after the verdict is
    # committed cannot revert it (#1972).
    with best_effort(f"AI review failed for creative {creative_id}") as review:
        with AdminCreativeUoW(tenant_id) as uow:
            assert uow.creatives is not None

            # Run AI review
            ai_result = _ai_review_creative_impl(
                tenant_id=tenant_id,
                creative_id=creative_id,
                principal_id=principal_id,
                account_id=account_id,
                db_session=uow.session,
                promoted_offering=None,
            )

            logger.info(f"[AI Review Async] Review completed for {creative_id}: {ai_result['status']}")

            # Update creative status in database
            creative = uow.creatives.get_by_id(creative_id, principal_id, account_id=account_id)

            if creative:
                creative.status = ai_result["status"]

                # Store AI reasoning in creative data
                if not isinstance(creative.data, dict):
                    creative.data = {}
                creative.data["ai_review"] = {
                    "decision": ai_result["status"],
                    "reason": ai_result.get("reason", ""),
                    "ai_reason": ai_result.get("ai_reason"),
                    "ai_recommendation": ai_result.get("ai_recommendation"),
                    "confidence": ai_result.get("confidence", "medium"),
                    "reviewed_at": datetime.now(UTC).isoformat(),
                }

                uow.creatives.update_data(creative, creative.data)
                creative_format_str = CreativeFormatIdentity.from_row(creative).label

                # Collect Slack notification data for post-commit
                if slack_webhook_url and principal_name:
                    ai_review_data = creative.data.get("ai_review", {})
                    ai_review_reason = ai_review_data.get("reason", "")

                    if ai_review_data.get("ai_reason"):
                        ai_review_reason = f"{ai_review_reason}\n\n*AI's Reasoning:* {ai_review_data.get('ai_reason')}"

                    if ai_review_data.get("ai_recommendation"):
                        ai_recommendation = ai_review_data.get("ai_recommendation", "").title()
                        ai_review_reason = f"{ai_review_reason}\n\n*AI Recommendation:* {ai_recommendation}"

                    slack_notification_data = {
                        "slack_webhook_url": slack_webhook_url,
                        "principal_name": principal_name,
                        "ai_review_reason": ai_review_reason,
                    }

                should_call_webhook = bool(webhook_url)
            else:
                logger.error(f"[AI Review Async] Creative not found: {creative_id}")

            # UoW auto-commits here

    if review.operator_message is not None:
        _record_ai_review_failure(tenant_id, creative_id, principal_id, account_id, review.operator_message)
        return

    logger.info(f"[AI Review Async] Database updated for {creative_id}: status={ai_result['status']}")

    # --- Post-commit side effects ---

    if slack_notification_data:
        with best_effort(f"[AI Review Async] Failed to send the Slack notification for creative {creative_id}"):
            from src.services.slack_notifier import get_slack_notifier

            tenant_config = {"features": {"slack_webhook_url": slack_notification_data["slack_webhook_url"]}}
            notifier = get_slack_notifier(tenant_config)
            notifier.notify_creative_pending(
                creative_id=creative_id,
                principal_name=slack_notification_data["principal_name"],
                format_type=creative_format_str,
                media_buy_id=None,
                tenant_id=tenant_id,
                ai_review_reason=slack_notification_data["ai_review_reason"],
            )
            logger.info(f"[AI Review Async] Slack notification sent for {creative_id}")

    if should_call_webhook:
        # run_async_in_sync_context, not asyncio.run: the sanctioned bridge
        # (disease-scan row 2). It takes a COROUTINE OBJECT and raises
        # TypeError on a coroutine FUNCTION, so it cannot silently no-op the
        # way submit() did. asyncio.run would also work now that this
        # function is a plain def on a pool worker with no running loop, but
        # that correctness would be incidental -- it was the live landmine
        # while the caller was async (#1972).
        run_async_in_sync_context(
            _call_webhook_for_creative_status(
                creative_id=creative_id, tenant_id=tenant_id, principal_id=principal_id, account_id=account_id
            )
        )
        logger.info(f"[AI Review Async] Webhook called for {creative_id}")


def _record_ai_review_failure(
    tenant_id: str, creative_id: str, principal_id: str, account_id: str, operator_message: str
) -> None:
    """Park a creative whose AI review raised at ``pending_review``, with ``ai_review_error`` saying so.

    The review's failure is already logged; *operator_message* is the text it was answered
    with, reference included. This writes it in a unit of work of its own, and a failure
    here is logged too rather than raised.
    """
    with best_effort(f"[AI Review Async] Failed to mark creative {creative_id} as pending"):
        with AdminCreativeUoW(tenant_id) as uow:
            assert uow.creatives is not None

            creative = uow.creatives.get_by_id(creative_id, principal_id, account_id=account_id)

            if creative:
                creative.status = "pending_review"
                if not isinstance(creative.data, dict):
                    creative.data = {}
                creative.data["ai_review_error"] = {
                    "error": operator_message,
                    "timestamp": datetime.now(UTC).isoformat(),
                }
                uow.creatives.update_data(creative, creative.data)
                # UoW auto-commits
                logger.info(f"[AI Review Async] Creative {creative_id} marked as pending_review due to error")


def get_ai_review_status(task_id: str) -> dict:
    """Get status of an AI review background task.

    Args:
        task_id: Task identifier

    Returns:
        Dict with keys: status (running|completed|failed), result (if completed), error (if failed)
    """
    _cleanup_completed_tasks()

    with _ai_review_lock:
        if task_id not in _ai_review_tasks:
            return {"status": "not_found", "error": "Task ID not found"}

        task_info = _ai_review_tasks[task_id]
        future = task_info["future"]

        if not future.done():
            return {"status": "running", "creative_id": task_info["creative_id"]}

        # Task is done - get result or exception
        result = future.result()
        return {"status": "completed", "result": result, "creative_id": task_info["creative_id"]}


def _create_review_record(
    creative_repo: "CreativeRepository",
    creative: Creative,
    ai_result: dict,
):
    """Create a CreativeReview record from AI review result.

    Args:
        creative_repo: CreativeRepository instance (handles DB access)
        creative: The reviewed creative; the record names its whole key
        ai_result: Result dict from AI review with keys:
            - status: "approved", "pending", or "rejected"
            - reason: Explanation from AI
            - confidence: "high", "medium", or "low"
            - confidence_score: Float 0.0-1.0
            - policy_triggered: Policy that was triggered
            - ai_recommendation: Optional AI recommendation if different from final
    """
    from src.core.database.models import CreativeReview

    review_id = f"review_{uuid.uuid4().hex[:12]}"

    review_record = CreativeReview(
        review_id=review_id,
        creative_id=creative.creative_id,
        tenant_id=creative.tenant_id,
        principal_id=creative.principal_id,
        account_id=creative.account_id,
        reviewed_at=datetime.now(UTC),
        review_type="ai",
        reviewer_email=None,
        ai_decision=ai_result.get("ai_recommendation") or ai_result["status"],
        confidence_score=ai_result.get("confidence_score"),
        policy_triggered=ai_result.get("policy_triggered"),
        reason=ai_result.get("reason"),
        recommendations=None,
        human_override=False,
        final_decision=ai_result["status"],
    )

    creative_repo.create_review(review_record)

    logger.debug(f"Created review record {review_id} for creative {creative.creative_id}")


def _ai_review_creative_impl(
    tenant_id, creative_id, *, principal_id, account_id, db_session=None, promoted_offering=None
):
    """Internal implementation: Run AI review of the creative on its whole key and return dict result.

    When db_session is provided (e.g. from a caller's UoW), uses that session.
    When db_session is None (e.g. from Flask endpoint), creates its own UoW.

    Returns dict with keys:
    - status: "approved", "pending", or "rejected"
    - reason: explanation from AI
    - confidence: "high", "medium", or "low"
    - error: error message if failed
    """
    import time

    from src.core.metrics import (
        active_ai_reviews,
        ai_review_duration,
        record_ai_review_error,
    )

    start_time = time.time()
    active_ai_reviews.labels(tenant_id=tenant_id).inc()

    try:
        return _ai_review_creative_impl_inner(
            tenant_id=tenant_id,
            creative_id=creative_id,
            principal_id=principal_id,
            account_id=account_id,
            db_session=db_session,
            promoted_offering=promoted_offering,
        )
    except (AIProviderError, TimeoutError) as e:
        # The provider failed the call (run_agent classifies it: unreachable, refused, or an
        # unusable answer) or did not answer within the review's timeout: the creative waits
        # for a human. Anything else is a fault and reaches the caller.
        # Record error metrics (error_type bounded to a fixed enum)
        record_ai_review_error(tenant_id=tenant_id, error=e)
        return {
            "status": "pending_review",
            "error": safe_error_message(e, "AI review failed"),
            "reason": "AI review failed - requires manual approval",
        }
    finally:
        # Record duration and decrement active reviews
        duration = time.time() - start_time
        ai_review_duration.observe(duration)
        active_ai_reviews.labels(tenant_id=tenant_id).dec()


def _ai_review_creative_impl_inner(
    tenant_id,
    creative_id,
    principal_id,
    account_id,
    db_session,
    promoted_offering,
):
    """Core AI review logic. Extracted to avoid deep nesting from UoW context manager.

    When db_session is provided, uses it directly (caller owns lifecycle).
    When db_session is None, creates an AdminCreativeUoW and uses its session.
    """
    from src.core.database.repositories.media_buy import MediaBuyRepository
    from src.core.database.repositories.product import ProductRepository
    from src.core.database.repositories.tenant_config import TenantConfigRepository
    from src.core.metrics import ai_review_confidence, record_ai_review
    from src.services.ai import AIServiceFactory, TenantAIConfig
    from src.services.ai.agents.review_agent import (
        create_review_agent,
        parse_confidence_score,
        review_creative_async,
    )

    cm = AdminCreativeUoW(tenant_id) if db_session is None else contextlib.nullcontext()
    with cm as uow:
        if uow is not None:
            # Use repos from UoW — don't create duplicates
            assert uow.tenant_config is not None and uow.creatives is not None
            assert uow.media_buys is not None and uow.products is not None
            tenant_config_repo = uow.tenant_config
            creative_repo = uow.creatives
            mb_repo = uow.media_buys
            product_repo = uow.products
        else:
            # Caller owns session — create repos manually
            tenant_config_repo = TenantConfigRepository(db_session, tenant_id)
            creative_repo = CreativeRepository(db_session, tenant_id)
            mb_repo = MediaBuyRepository(db_session, tenant_id)
            product_repo = ProductRepository(db_session, tenant_id)

        tenant = tenant_config_repo.get_tenant()
        if not tenant:
            return {"status": "pending_review", "error": "Tenant not found", "reason": "Configuration error"}

        # The model the review runs on, or None: the same resolution the
        # creative-management page asks (`tenant_ai_enabled`) for its `has_ai_review` flag,
        # so the page and this impl cannot disagree about whether a review can run.
        model = AIServiceFactory().build(TenantAIConfig.from_tenant(tenant))
        if model is None:
            return {
                "status": "pending_review",
                "error": "AI not configured",
                "reason": "AI review unavailable - requires manual approval",
            }

        if not tenant.creative_review_criteria:
            return {
                "status": "pending_review",
                "error": "Creative review criteria not configured",
                "reason": "AI review unavailable - requires manual approval",
            }

        creative = creative_repo.get_by_id(creative_id, principal_id, account_id=account_id)

        if not creative:
            return {"status": "pending_review", "error": "Creative not found", "reason": "Configuration error"}

        # Get media buy and promoted offering if not provided
        if promoted_offering is None:
            promoted_offering = "Unknown"
            if creative.data.get("media_buy_id"):
                media_buy = mb_repo.get_by_id(creative.data["media_buy_id"])
                if media_buy and media_buy.raw_request:
                    packages = media_buy.raw_request.get("packages", [])
                    if packages:
                        product_id = packages[0].get("product_id")
                        if product_id:
                            product = product_repo.get_by_id(product_id)
                            if product:
                                promoted_offering = product.name

        # Create Pydantic AI agent and run review
        agent = create_review_agent(model)

        # Run async agent in a separate thread to avoid event loop conflicts with Flask
        def run_review_in_thread():
            """Run async review code in a new thread with its own event loop."""
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                return loop.run_until_complete(
                    review_creative_async(
                        agent=agent,
                        review_criteria=tenant.creative_review_criteria,
                        creative_name=creative.name,
                        creative_format=CreativeFormatIdentity.from_row(creative).label,
                        promoted_offering=promoted_offering,
                        creative_data=creative.data,
                    )
                )
            finally:
                loop.close()

        with ThreadPoolExecutor() as executor:
            future = executor.submit(run_review_in_thread)
            review_result = future.result(timeout=60)

        # Extract results from structured output
        decision = review_result.decision
        confidence_str = review_result.confidence
        confidence_score = parse_confidence_score(confidence_str)

        # Get AI policy from tenant (with defaults)
        ai_policy_data = tenant.ai_policy if tenant.ai_policy else {}
        # Thresholds represent MINIMUM confidence required for automatic action
        auto_approve_threshold = ai_policy_data.get("auto_approve_threshold", 0.90)  # Need 90%+ to auto-approve
        auto_reject_threshold = ai_policy_data.get("auto_reject_threshold", 0.90)  # Need 90%+ to auto-reject
        sensitive_categories = ai_policy_data.get("always_require_human_for", ["political", "healthcare", "financial"])

        # Check if creative is in sensitive category (extract from data or infer from tags)
        creative_category = None
        if creative.data:
            creative_category = creative.data.get("category")
            # Also check tags if available
            if not creative_category and "tags" in creative.data:
                for tag in creative.data.get("tags", []):
                    if tag.lower() in [cat.lower() for cat in sensitive_categories]:
                        creative_category = tag.lower()
                        break

        # Check if this creative requires human review by category
        if creative_category and creative_category.lower() in [cat.lower() for cat in sensitive_categories]:
            result_dict = {
                "status": "pending_review",
                "reason": f"Category '{creative_category}' requires human review per policy",
                "confidence": confidence_str,
                "confidence_score": confidence_score,
                "policy_triggered": "sensitive_category",
            }
            _create_review_record(creative_repo, creative, result_dict)
            # Record metrics
            record_ai_review(tenant_id=tenant_id, decision="pending_review", policy_triggered="sensitive_category")
            ai_review_confidence.labels(decision="pending_review").observe(confidence_score)
            return result_dict

        # Apply confidence-based thresholds
        # decision is already extracted from review_result.decision above

        if "APPROVE" in decision and "REQUIRE" not in decision:
            # AI wants to approve - check confidence threshold
            if confidence_score >= auto_approve_threshold:
                result_dict = {
                    "status": "approved",
                    "reason": review_result.reason,
                    "confidence": confidence_str,
                    "confidence_score": confidence_score,
                    "policy_triggered": "auto_approve",
                }
                _create_review_record(creative_repo, creative, result_dict)
                # Record metrics
                record_ai_review(tenant_id=tenant_id, decision="approved", policy_triggered="auto_approve")
                ai_review_confidence.labels(decision="approved").observe(confidence_score)
                return result_dict
            else:
                result_dict = {
                    "status": "pending_review",
                    "reason": f"AI recommended approval with {confidence_score:.0%} confidence (below {auto_approve_threshold:.0%} threshold). Human review recommended.",
                    "confidence": confidence_str,
                    "confidence_score": confidence_score,
                    "policy_triggered": "low_confidence_approval",
                    "ai_recommendation": "approve",
                    "ai_reason": review_result.reason,
                }
                _create_review_record(creative_repo, creative, result_dict)
                # Record metrics
                record_ai_review(
                    tenant_id=tenant_id, decision="pending_review", policy_triggered="low_confidence_approval"
                )
                ai_review_confidence.labels(decision="pending_review").observe(confidence_score)
                return result_dict

        elif "REJECT" in decision:
            # AI wants to reject - check confidence threshold
            if confidence_score >= auto_reject_threshold:
                result_dict = {
                    "status": "rejected",
                    "reason": review_result.reason,
                    "confidence": confidence_str,
                    "confidence_score": confidence_score,
                    "policy_triggered": "auto_reject",
                }
                _create_review_record(creative_repo, creative, result_dict)
                # Record metrics
                record_ai_review(tenant_id=tenant_id, decision="rejected", policy_triggered="auto_reject")
                ai_review_confidence.labels(decision="rejected").observe(confidence_score)
                return result_dict
            else:
                result_dict = {
                    "status": "pending_review",
                    "reason": f"AI recommended rejection with {confidence_score:.0%} confidence (below {auto_reject_threshold:.0%} threshold). Human review recommended.",
                    "confidence": confidence_str,
                    "confidence_score": confidence_score,
                    "policy_triggered": "uncertain_rejection",
                    "ai_recommendation": "reject",
                    "ai_reason": review_result.reason,
                }
                _create_review_record(creative_repo, creative, result_dict)
                # Record metrics
                record_ai_review(tenant_id=tenant_id, decision="pending_review", policy_triggered="uncertain_rejection")
                ai_review_confidence.labels(decision="pending_review").observe(confidence_score)
                return result_dict

        # Default: uncertain or "REQUIRE HUMAN APPROVAL"
        result_dict = {
            "status": "pending_review",
            "reason": "AI could not make confident decision. Human review required.",
            "confidence": confidence_str,
            "confidence_score": confidence_score,
            "policy_triggered": "uncertain",
            "ai_reason": review_result.reason,
        }
        _create_review_record(creative_repo, creative, result_dict)
        # Record metrics
        record_ai_review(tenant_id=tenant_id, decision="pending_review", policy_triggered="uncertain")
        ai_review_confidence.labels(decision="pending_review").observe(confidence_score)
        return result_dict


@creatives_bp.route(f"{_CREATIVE_KEY_PATH}/ai-review", methods=["POST"])
@log_admin_action("ai_review_creative")
@require_tenant_access()
def ai_review_creative(tenant_id, principal_id, account_id, creative_id, **kwargs):
    """Flask endpoint wrapper for AI review."""
    result = _ai_review_creative_impl(tenant_id, creative_id, principal_id=principal_id, account_id=account_id)

    if "error" in result:
        raise AIReviewUnavailable(f"AI review of creative {creative_id}: {result['error']}", details=(result["error"],))

    return jsonify(
        {
            "success": True,
            "status": result["status"],
            "reason": result["reason"],
            "confidence": result.get("confidence", "medium"),
        }
    )
