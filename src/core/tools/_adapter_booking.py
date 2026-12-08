"""Seller state required by a legacy adapter's completed booking.

The adapter reports facts about its order. Its caller owns the workflow/job
rows and the transaction that releases their notifications and workers.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.adapters.base import AdapterCreateResult
    from src.core.database.repositories.uow import MediaBuyUoW
    from src.core.resolved_identity import ResolvedIdentity
    from src.core.schemas import MediaPackage, Principal


def _notify_activation(tenant_id: str, principal: Principal, step_id: str, details: dict[str, Any]) -> None:
    """The existing operator notice, after the seller commits and closes."""
    from src.adapters.gam.managers.workflow import GAMWorkflowManager
    from src.core.audit_logger import get_audit_logger

    audit = get_audit_logger("google_ad_manager", tenant_id)
    audit.log_success(f"Created activation approval workflow step: {step_id}")
    GAMWorkflowManager(tenant_id, principal=principal, audit_logger=audit)._send_workflow_notification(step_id, details)


def record_adapter_booking_requirements(
    uow: MediaBuyUoW,
    *,
    result: AdapterCreateResult,
    media_buy_id: str,
    identity: ResolvedIdentity,
    webhook_url: str | None,
    packages: list[MediaPackage],
) -> None:
    """Join required seller rows; defer effects through their owning transaction.

    Only identifiers, request values and the principal DTO cross commit. A
    required write raises through the caller, so it cannot report completion
    after losing this state. Preview and rollback discard the same writes and
    effects, through the existing UoW boundary.

    The caller projects ``webhook_url`` from its already-accepted registration;
    this helper neither ingests protocol configuration nor validates credentials.
    """
    from src.core.database.repositories.uow import SyncJobUoW, WorkflowUoW

    if result.requires_activation_approval:
        from src.adapters.gam.managers.workflow import activation_workflow_details

        workflows = uow.join(WorkflowUoW).workflows
        assert workflows is not None
        assert uow.media_buys is not None
        details = activation_workflow_details(result.media_buy_id, packages)
        step = workflows.create_adapter_step(
            principal_id=identity.principal.principal_id,
            step_prefix="a",
            step_type="approval",
            owner="publisher",
            status="approval",
            tool_name="activate_gam_order",
            request_data=details,
            transaction_details={"gam_order_id": result.media_buy_id},
            object_mappings=[{"object_type": "media_buy", "object_id": media_buy_id, "action": "activate"}],
        )
        uow.media_buys.after_commit(
            partial(_notify_activation, identity.tenant_id, identity.principal, step.step_id, details),
            label="notify GAM activation review",
        )
    if result.requires_order_approval_polling:
        from src.services.order_approval_service import start_order_approval_background

        jobs = uow.join(SyncJobUoW).sync_jobs
        assert jobs is not None
        start_order_approval_background(
            jobs,
            order_id=result.media_buy_id,
            media_buy_id=media_buy_id,
            principal_id=identity.principal.principal_id,
            webhook_url=webhook_url,
        )
