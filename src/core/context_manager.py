"""Context persistence manager for A2A protocol support."""

import asyncio
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from adcp.webhooks import GeneratedTaskStatus
from pydantic import BaseModel
from rich.console import Console
from sqlalchemy import literal, select
from sqlalchemy import update as sa_update
from sqlalchemy.sql import func

from src.core.async_utils import pin_task
from src.core.database.database_session import DatabaseManager
from src.core.database.jsonb_append import jsonb_list_append
from src.core.database.models import Context, ObjectWorkflowMapping, WorkflowStep
from src.core.database.models import Context as DBContext
from src.core.database.repositories.workflow import append_step_comment, build_context, build_workflow_step
from src.core.exceptions import AdCPSalesAgentError, AdCPValidationError, adcp_error_for
from src.core.schemas._base import AdcpErrorResponse
from src.core.security.outbound_http import OutboundError
from src.core.tools._wire import to_wire
from src.core.webhook_validator import (
    webhook_url_for_log,
)
from src.core.webhooks.delivery import WebhookTaskContext
from src.core.webhooks.registration import ValidatedWebhookRegistration
from src.services.protocol_webhook_service import get_protocol_webhook_service

logger = logging.getLogger(__name__)

console = Console()


def _log_webhook_send_outcome(config_url: str, sent: bool) -> None:
    """Log webhook delivery result; never treat ``False`` as success.

    ``config_url`` is sanitized to ``scheme://host/path`` so credentials in
    userinfo/query never reach the console (AdCP L1 SSRF log hygiene).
    """
    safe_url = webhook_url_for_log(config_url)
    if sent:
        console.print(f"[green]✅ Webhook sent successfully for {safe_url}[/green]")
    else:
        console.print(f"[red]❌ Webhook not delivered for {safe_url} (send_notification returned False)[/red]")


def _log_webhook_refusal(
    refusal: AdCPSalesAgentError,
    *,
    config_url: str,
    tenant_id: str | None,
    principal_id: str | None,
    step_id: str | None,
) -> None:
    """Record a SELLER'S REFUSAL of a push notification, enumerably.

    One function because the refusal arrives on BOTH send arms — raised inline when
    there is no running loop, and raised inside the scheduled task when there is —
    and a record spelled twice is a record that drifts. The async arm reaches it
    through ``_log_task_result``.

    ``logger.error``, not ``console.print``, for the reason the sibling
    stash-refusal branch gives: this path produces no ``WebhookDeliveryOutcome``
    and no ``webhook_delivery_log`` row, so this line is the refusal's ONLY
    surface, and an operator has to be able to list which buyers stopped
    receiving webhooks and why.

    The refusal's CODE and FIELD are those enumerable facts. No text is read off
    it: ``message``, ``recovery`` and ``suggestion`` are read-only properties over
    ``CODE_TABLE`` (ADR-010), so they are a function of the code and name nothing
    specific to this registration. The URL is sanitized to ``scheme://host/path``
    (AdCP L1 SSRF log hygiene) — a token can ride in userinfo or the query.
    """
    logger.error(
        "Refusing to send push notification: %s on %s (tenant=%s, principal=%s, step=%s, url=%s)",
        refusal.error_code,
        refusal.field or "the registration",
        tenant_id,
        principal_id,
        step_id,
        webhook_url_for_log(config_url),
    )


# Fire-and-forget webhook tasks are pinned against asyncio's weak-ref GC via
# the shared src.core.async_utils.pin_task helper (single source of truth;
# see its docstring). (Leak triage #6 from the production OOM-cycle
# investigation: untracked create_task at context_manager.py was the smoking
# gun.)


class ContextManager(DatabaseManager):
    """Manages persistent context for conversations and tasks.

    Inherits from DatabaseManager for standardized session management.
    """

    def __init__(self):
        super().__init__()

    def create_context(
        self,
        tenant_id: str,
        principal_id: str,
        initial_conversation: list[dict[str, Any]] | None = None,
        *,
        account_id: str | None = None,
    ) -> Context:
        """Create a new context for asynchronous operations.

        Note: Synchronous operations don't need a context.
        This is only for async/HITL workflows where we need to track conversation.

        Args:
            tenant_id: The tenant ID
            principal_id: The principal ID
            initial_conversation: Optional initial conversation history

        Returns:
            The created Context object
        """
        # Row construction lives in the repository layer so this manager and
        # WorkflowRepository cannot drift apart (#2002). The
        # commit/refresh/expunge behaviour below is unchanged for the callers
        # that still hold a ContextManager.
        context = build_context(
            self.session,
            tenant_id=tenant_id,
            principal_id=principal_id,
            account_id=account_id,
            initial_conversation=initial_conversation,
        )
        context_id = context.context_id

        try:
            self.session.commit()
            console.print(f"[green]Created context {context_id} for principal {principal_id}[/green]")
            # Refresh to get any database-generated values
            self.session.refresh(context)
            # Detach from session
            self.session.expunge(context)
            return context
        except Exception as e:
            self.session.rollback()
            console.print(f"[red]Failed to create context: {e}[/red]")
            raise
        finally:
            # DatabaseManager handles session cleanup differently
            pass

    def get_context(self, context_id: str) -> Context | None:
        """Get a context by ID.

        Args:
            context_id: The context ID

        Returns:
            The Context object or None if not found
        """
        session = self.session
        try:
            stmt = select(Context).filter_by(context_id=context_id)

            context = session.scalars(stmt).first()
            if context:
                # Detach from session
                session.expunge(context)
            return context
        finally:
            session.close()

    def get_or_create_context(
        self,
        tenant_id: str,
        principal_id: str,
        context_id: str | None = None,
        is_async: bool = False,
        *,
        account_id: str | None = None,
    ) -> Context | None:
        """Get existing context or create new one if needed.

        For synchronous operations, returns None.
        For asynchronous operations, returns or creates a context.

        Args:
            tenant_id: The tenant ID
            principal_id: The principal ID
            context_id: Optional existing context ID
            is_async: Whether this is an async operation needing context

        Returns:
            Context object for async operations, None for sync operations
        """
        if not is_async:
            return None

        if context_id:
            return self.get_context(context_id)
        else:
            return self.create_context(tenant_id, principal_id, account_id=account_id)

    def update_activity(self, context_id: str) -> None:
        """Update the last activity timestamp for a context.

        Args:
            context_id: The context ID
        """
        try:
            stmt = select(Context).filter_by(context_id=context_id)
            context = self.session.scalars(stmt).first()
            if context:
                context.last_activity_at = datetime.now(UTC)
                self.session.commit()
        finally:
            # DatabaseManager handles session cleanup differently
            pass

    def create_workflow_step(
        self,
        context_id: str,
        step_type: str,  # tool_call, approval, notification, etc.
        owner: str,  # principal, publisher, system - who needs to act
        status: str = "pending",  # pending, in_progress, completed, failed, requires_approval
        tool_name: str | None = None,
        request_data: dict[str, Any] | Any | None = None,
        response_data: dict[str, Any] | None = None,
        assigned_to: str | None = None,
        error_message: str | None = None,
        transaction_details: dict[str, Any] | None = None,
        object_mappings: list[dict[str, str]] | None = None,
        initial_comment: str | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> WorkflowStep:
        """Create a workflow step in the database.

        Args:
            context_id: The context ID
            step_type: Type of step (tool_call, approval, etc.)
            owner: Who needs to act (principal=advertiser, publisher=seller, system=automated)
            status: Step status
            tool_name: Optional tool name if this is a tool call
            request_data: Original request data (dict or Pydantic model — serialized at this boundary)
            response_data: Response/result data
            assigned_to: Specific user/system if assigned
            error_message: Error message if failed
            transaction_details: Actual API calls made
            object_mappings: List of objects this step relates to [{object_type, object_id, action}]
            initial_comment: Optional initial comment to add
            request_metadata: Extra metadata to merge into request_data after serialization

        Returns:
            The created WorkflowStep object
        """
        # Row construction (Pydantic boundary serialization, request_metadata
        # merge, comments seeding, completed_at rule, object mappings) lives in
        # the repository layer so this manager and WorkflowRepository cannot
        # drift apart (#2002). The commit/refresh/expunge/close
        # behaviour below is unchanged for the callers that still hold a
        # ContextManager.
        session = self.session
        try:
            step = build_workflow_step(
                session,
                context_id=context_id,
                step_type=step_type,
                owner=owner,
                status=status,
                tool_name=tool_name,
                request_data=request_data,
                response_data=response_data,
                assigned_to=assigned_to,
                error_message=error_message,
                transaction_details=transaction_details,
                object_mappings=object_mappings,
                initial_comment=initial_comment,
                request_metadata=request_metadata,
            )
            step_id = step.step_id

            session.commit()
            session.refresh(step)
            # Detach from session
            session.expunge(step)
            console.print(f"[green]Created workflow step {step_id} for context {context_id}[/green]")
            return step
        except Exception as e:
            session.rollback()
            console.print(f"[red]Failed to create workflow step: {e}[/red]")
            raise
        finally:
            session.close()

    def update_workflow_step(
        self,
        step_id: str,
        status: str | None = None,
        response_data: BaseModel | dict[str, Any] | None = None,
        error_message: str | None = None,
        transaction_details: dict[str, Any] | None = None,
        add_comment: dict[str, str] | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Update a workflow step's status and data.

        Args:
            step_id: The step ID
            status: New status
            response_data: Response/result data: the response MODEL, or a document a
                caller composed (``record_step_result`` composes response plus request
                into one; the approval services write small status documents). A caller
                holding a model hands it over as is and never calls ``.model_dump()``.
            error_message: Error message if failed
            transaction_details: Actual API calls made
            add_comment: Optional comment to add {user, comment}
            tenant_id: Tenant scope — joins through Context for isolation.
                If provided, the step must belong to this tenant or no update occurs.
        """
        # The persistence edge: a model becomes the stored document HERE, by type, and
        # nowhere upstream (CLAUDE.md pattern 4). A composed dict is stored as composed.
        if isinstance(response_data, BaseModel):
            response_data = response_data.model_dump(mode="json")
        session = self.session
        try:
            stmt = select(WorkflowStep).filter_by(step_id=step_id)
            if tenant_id:
                stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)

            step = session.scalars(stmt).first()
            if step:
                old_status = step.status  # Capture old status before changing

                if status:
                    step.status = status
                    if status in ["completed", "failed"] and not step.completed_at:
                        step.completed_at = datetime.now(UTC)

                if response_data is not None:
                    step.response_data = response_data
                if error_message is not None:
                    step.error_message = error_message
                if transaction_details is not None:
                    step.transaction_details = transaction_details

                if add_comment:
                    # Single-statement atomic append (salesagent-pgqs): the
                    # old whole-list write-back erased concurrent comments.
                    # Autoflush pushes the pending field updates above first;
                    # the instance's stale comments are expired below.
                    append_step_comment(
                        session,
                        step_id,
                        user=add_comment.get("user", "system"),
                        text=add_comment.get("text", add_comment.get("comment", "")),
                        tenant_id=tenant_id,
                    )
                    session.expire(step, ["comments"])

                # DEBUG: Log the condition check values BEFORE commit
                console.print("[magenta]🔍 PRE-COMMIT WEBHOOK DEBUG:[/magenta]")
                console.print("[magenta]   update_workflow_step called with:[/magenta]")
                console.print(f"[magenta]     step_id={step_id}[/magenta]")
                console.print(f"[magenta]     status parameter={status}[/magenta]")
                console.print("[magenta]   Database state BEFORE commit:[/magenta]")
                console.print(f"[magenta]     old_status={old_status}[/magenta]")
                console.print(f"[magenta]     new step.status={step.status}[/magenta]")
                console.print("[magenta]   Condition evaluation:[/magenta]")
                console.print(f"[magenta]     status parameter truthy? {bool(status)}[/magenta]")
                console.print(f"[magenta]     step object exists? {step is not None}[/magenta]")
                console.print(f"[magenta]     Will trigger webhook? {status and step}[/magenta]")

                session.commit()
                console.print(f"[green]✅ Updated workflow step {step_id} (committed to database)[/green]")

                # DEBUG: Log the condition check values AFTER commit
                console.print("[yellow]🔍 POST-COMMIT WEBHOOK DEBUG:[/yellow]")
                console.print(f"[yellow]   status={status}[/yellow]")
                console.print(f"[yellow]   old_status={old_status}[/yellow]")
                console.print(f"[yellow]   step exists={step is not None}[/yellow]")
                console.print(f"[yellow]   Webhook trigger condition (status and step): {status and step}[/yellow]")

                # Send push notifications if status changed
                if status and step:
                    console.print(f"[blue]🚀 WEBHOOK: Calling _send_push_notifications for step {step_id}[/blue]")
                    self._send_push_notifications(step, status)
                else:
                    console.print(f"[yellow]⚠️ WEBHOOK SKIPPED: status={status}, step={step is not None}[/yellow]")
        finally:
            session.close()

    def audit_workflow_step_failure(self, step_id: str, exc: Exception) -> None:
        """Mark a workflow step failed with the spec two-layer envelope as ``response_data``.

        The webhook delivery path at ``_send_push_notifications`` emits
        ``step.response_data`` to push notification subscribers. Without
        structured payload, async subscribers receive ``status=failed`` with
        an empty body. This helper serializes the same ``AdcpErrorResponse`` the
        boundary answers a synchronous failure with, so async and sync paths see
        the same wire shape.

        Untyped exceptions are normalized to ``AdCPSalesAgentError`` via
        ``adcp_error_for``. Wire-code enforcement ensures webhook
        subscribers only see codes the pinned table classifies.

        Wraps the ``update_workflow_step`` call in ``try/except`` so a DB
        hiccup during audit doesn't replace the original exception that the
        caller is about to re-raise.
        """

        try:
            source = adcp_error_for(exc)

            response_data = to_wire(AdcpErrorResponse.of(source))
            error_message = source.message or str(source)

            self.update_workflow_step(
                step_id,
                status="failed",
                error_message=error_message,
                response_data=response_data,
            )
        except Exception:
            # Original exception must survive — log and swallow so the caller's
            # bare ``raise`` propagates the real error to the buyer.
            logger.exception(
                "Failed to audit workflow_step %s after exception — original exception will still re-raise",
                step_id,
            )

    def audit_workflow_step_failure_if_present(self, step: WorkflowStep | None, exc: Exception) -> None:
        """Mark ``step`` as failed if it exists; do not re-raise.

        Standalone variant of :py:meth:`audit_workflow_step_failure_ctx` for callers
        that need to interleave additional observability (e.g., Slack
        notification on the untyped branch in ``_create_media_buy_impl``)
        between the workflow-step audit and the re-raise. The caller
        re-raises explicitly.

        ``audit_workflow_step_failure`` is internally wrapped in
        try/except so a DB hiccup during audit cannot shadow the original
        exception when the caller re-raises.
        """
        if step is not None:
            self.audit_workflow_step_failure(step.step_id, exc)

    @contextmanager
    def audit_workflow_step_failure_ctx(self, get_step: "Callable[[], WorkflowStep | None]") -> Iterator[None]:
        """Context manager: mark the workflow step as failed if any exception escapes the block.

        Single source of truth for "what happens when an _impl owning a
        workflow step fails". Wraps the try-body so the wire-shape envelope
        is threaded into ``response_data`` and async webhook subscribers
        see the same shape the synchronous caller receives.

        Accepts a ``get_step`` callable (typically ``lambda: step``) rather
        than the step directly. Workflow steps are constructed INSIDE the
        guarded block (after early validation), so the callable closure
        resolves the current step value at exception time — not at entry,
        when it may still be ``None``.

        Re-raises the original exception unchanged. Delegates the actual
        audit work to :py:meth:`audit_workflow_step_failure_if_present` so the two
        public APIs (context manager + standalone helper) share the same
        underlying call.
        """
        try:
            yield
        except Exception as exc:
            self.audit_workflow_step_failure_if_present(get_step(), exc)
            raise

    def audit_workflow_step_result(
        self,
        step_id: str,
        response_obj: BaseModel,
        *,
        status: str = "completed",
        error_message: str | None = None,
        add_comment: dict[str, str] | None = None,
        request_obj: BaseModel | None = None,
    ) -> None:
        """Persist a workflow step's result, serializing the response inside ContextManager.

        Owns the ``model_dump`` that the update-media-buy ``_impl`` previously
        open-coded as ``update_workflow_step(..., response_data=<obj>.model_dump(mode="json"))``,
        keeping serialization in the persistence layer (the no-model_dump-in-_impl
        boundary). ``status`` reflects the outcome — ``"completed"`` for a success
        result, ``"failed"`` for an adapter-returned error variant,
        ``"requires_approval"`` for a pending-approval step. ``request_obj``, when
        given, is serialized under the ``request_data`` key so the approval step
        records the originating request alongside the response.
        """
        response_data = response_obj.model_dump(mode="json")
        if request_obj is not None:
            response_data["request_data"] = request_obj.model_dump(mode="json")
        self.update_workflow_step(
            step_id,
            status=status,
            response_data=response_data,
            error_message=error_message,
            add_comment=add_comment,
        )

    def mark_human_needed(
        self,
        context_id: str,
        reason: str,
        clarification_details: str | None = None,
    ) -> None:
        """Mark that human intervention is needed for this context.

        Args:
            context_id: The context ID
            reason: Why human review is needed
            clarification_details: Additional details about what needs review
        """
        self.create_workflow_step(
            context_id=context_id,
            step_type="approval",
            owner="publisher",  # Publisher needs to review
            status="requires_approval",
            request_data={
                "reason": reason,
                "details": clarification_details,
            },
            initial_comment=reason,
        )

    def get_pending_steps(
        self,
        owner: str | None = None,
        assigned_to: str | None = None,
        tenant_id: str | None = None,
    ) -> list[WorkflowStep]:
        """Get pending workflow steps from the work queue.

        The owner field tells us who needs to act:
        - 'principal': waiting on the advertiser/buyer
        - 'publisher': waiting on the publisher/seller
        - 'system': automated system processing

        Args:
            owner: Filter by owner (principal, publisher, system)
            assigned_to: Filter by specific assignee
            tenant_id: Tenant scope — joins through Context for isolation.
                If provided, only steps belonging to this tenant are returned.

        Returns:
            List of pending WorkflowStep objects
        """
        session = self.session
        try:
            stmt = select(WorkflowStep).where(WorkflowStep.status.in_(["pending", "requires_approval"]))

            if tenant_id:
                stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)

            if owner:
                stmt = stmt.where(WorkflowStep.owner == owner)
            if assigned_to:
                stmt = stmt.where(WorkflowStep.assigned_to == assigned_to)

            steps = session.scalars(stmt).all()
            # Detach all from session
            for step in steps:
                session.expunge(step)
            return list(steps)
        finally:
            session.close()

    def get_object_lifecycle(
        self, object_type: str, object_id: str, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Get all workflow steps for an object's lifecycle.

        Args:
            object_type: Type of object (media_buy, creative, product, etc.)
            object_id: The object's ID
            tenant_id: Tenant scope — joins through Context for isolation.
                If provided, only mappings belonging to this tenant are returned.

        Returns:
            List of workflow steps with their details
        """
        session = self.session
        try:
            # Query object mappings to find all related steps, scoped to tenant via Context join
            stmt = (
                select(ObjectWorkflowMapping)
                .join(WorkflowStep)
                .where(
                    ObjectWorkflowMapping.object_type == object_type,
                    ObjectWorkflowMapping.object_id == object_id,
                )
                .order_by(ObjectWorkflowMapping.created_at)
            )
            if tenant_id:
                stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)

            mappings = session.scalars(stmt).all()

            lifecycle = []
            for mapping in mappings:
                step = mapping.workflow_step
                if step:
                    lifecycle.append(
                        {
                            "step_id": step.step_id,
                            "action": mapping.action,
                            "step_type": step.step_type,
                            "status": step.status,
                            "owner": step.owner,
                            "assigned_to": step.assigned_to,
                            "created_at": step.created_at.isoformat() if step.created_at else None,
                            "completed_at": step.completed_at.isoformat() if step.completed_at else None,
                            "tool_name": step.tool_name,
                            "error_message": step.error_message,
                            "comments": step.comments,
                        }
                    )

            return lifecycle
        finally:
            session.close()

    def add_message(self, context_id: str, role: str, content: str) -> None:
        """Add a message to the conversation history.

        This is for human-readable messages (clarifications, refinements).
        Tool calls and operational steps go in workflow_steps.

        Args:
            context_id: The context ID
            role: Message role (user, assistant, system)
            content: Message content
        """
        session = self.session
        try:
            # Single-statement atomic append: the old load-append-write-back
            # lost concurrent messages (and an in-place append on an
            # already-list history was never even flushed) — salesagent-pgqs.
            entry = func.jsonb_build_object(
                "role",
                literal(role),
                "content",
                literal(content),
                "timestamp",
                literal(datetime.now(UTC).isoformat()),
            )
            stmt = (
                sa_update(Context)
                .where(Context.context_id == context_id)
                .values(
                    conversation_history=jsonb_list_append(Context.conversation_history, entry),
                    last_activity_at=datetime.now(UTC),
                )
                .execution_options(synchronize_session=False)
            )
            session.execute(stmt)
            session.commit()
        finally:
            session.close()

    def set_tool_state(self, context_id: str, tool_name: str, state: dict[str, Any]) -> None:
        """Set the current tool state in a context.

        This is for tracking partial progress within a tool for HITL scenarios.

        Args:
            context_id: The context ID
            tool_name: The tool name
            state: The tool state
        """
        # For now, we can store this in the latest workflow step's response_data
        # or create a dedicated notification step
        pass

    def get_context_status(self, context_id: str) -> dict[str, Any]:
        """Get the overall status of a context by checking its workflow steps.

        Status is derived from the workflow steps, not stored in context itself.

        Args:
            context_id: The context ID

        Returns:
            Status information derived from workflow steps
        """
        session = self.session
        try:
            stmt = select(WorkflowStep).filter_by(context_id=context_id)
            steps = session.scalars(stmt).all()

            if not steps:
                return {"status": "no_steps", "summary": "No workflow steps created"}

            # Count steps by status
            status_counts = {"pending": 0, "in_progress": 0, "requires_approval": 0, "completed": 0, "failed": 0}

            for step in steps:
                if step.status in status_counts:
                    status_counts[step.status] += 1

            # Determine overall status
            if status_counts["failed"] > 0:
                overall_status = "has_failures"
            elif status_counts["requires_approval"] > 0:
                overall_status = "awaiting_approval"
            elif status_counts["pending"] > 0 or status_counts["in_progress"] > 0:
                overall_status = "pending_steps"
            else:
                overall_status = "all_completed"

            return {"status": overall_status, "counts": status_counts, "total_steps": len(steps)}
        finally:
            session.close()

    def get_contexts_for_principal(self, tenant_id: str, principal_id: str, limit: int = 10) -> list[Context]:
        """Get recent contexts for a principal.

        Args:
            tenant_id: The tenant ID
            principal_id: The principal ID
            limit: Maximum number of contexts to return

        Returns:
            List of Context objects ordered by last activity
        """
        session = self.session
        try:
            stmt = (
                select(Context)
                .filter_by(tenant_id=tenant_id, principal_id=principal_id)
                .order_by(Context.last_activity_at.desc())
                .limit(limit)
            )
            contexts = session.scalars(stmt).all()

            # Detach all from session
            for context in contexts:
                session.expunge(context)
            return list(contexts)
        finally:
            session.close()

    def link_workflow_to_object(
        self,
        step_id: str,
        object_type: str,
        object_id: str,
        action: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Link a workflow step to an object after the step is created.

        This is useful when you need to associate objects with a workflow step
        after the step has already been created.

        Args:
            step_id: The workflow step ID
            object_type: Type of object (media_buy, creative, product, etc.)
            object_id: The object's ID
            action: Optional action being performed (defaults to step_type)
            tenant_id: Tenant scope — joins through Context for isolation.
                If provided, the step must belong to this tenant or no link is created.
        """
        session = self.session
        try:
            # Get the step to use its step_type as default action
            stmt = select(WorkflowStep).filter_by(step_id=step_id)
            if tenant_id:
                stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
            step = session.scalars(stmt).first()

            if not step:
                console.print(f"[yellow]⚠️ Step {step_id} not found, cannot link object[/yellow]")
                return

            obj_mapping = ObjectWorkflowMapping(
                object_type=object_type,
                object_id=object_id,
                step_id=step_id,
                action=action or step.step_type,
                created_at=datetime.now(UTC),
            )
            session.add(obj_mapping)
            session.commit()
            console.print(f"[green]✅ Linked {object_type} {object_id} to workflow step {step_id}[/green]")
        except Exception as e:
            session.rollback()
            console.print(f"[red]Failed to link object to workflow: {e}[/red]")
            raise
        finally:
            session.close()

    def _send_push_notifications(self, step: WorkflowStep, new_status: str) -> None:
        """Send the push notification this step's request registered, once per mapping.

        Args:
            step: The workflow step that was updated
            new_status: The new status value
        """
        try:
            # step.object_mappings and step.context, not two hand-written selects:
            # both relationships already exist on WorkflowStep and express exactly
            # these two queries, keyed on the same columns.
            mappings = step.object_mappings

            if not mappings:
                console.print(f"[yellow]No object mappings found for step {step.step_id}[/yellow]")
                return

            context = step.context
            if not context:
                console.print(f"[yellow]No context found for step {step.step_id}[/yellow]")
                return

            tenant_id = context.tenant_id

            # ONE delivery per mapping, to the config the BUYER put on THIS request.
            #
            # This used to loop a second time over every active PushNotificationConfig the
            # principal had, and send the step's own stashed registration once per row —
            # the loop variable was never read. Every operation registers a config, so the
            # rows accumulate and the duplication grows with them: measured on the
            # storyboard tenant (run innet_200926_0647), one create emitted the same
            # payload to the same URL 3 times within 17ms, and AdCP.1
            # `compliance/universal/webhook-emission.yaml`'s
            # `expect_no_duplicate_webhook_on_replay` caps a logical event at one delivery.
            #
            # The registration is per REQUEST: `push_notification_config` names where the
            # answer to THIS operation goes. Persisted rows are the delivery-reporting
            # channel's fan-out (`webhook_delivery_service._deliver_to_config`, which does
            # read each config), and are not a second destination for a protocol
            # notification.
            for mapping in mappings:
                console.print(
                    f"[cyan]📦 Processing mapping: {mapping.object_type} {mapping.object_id} action={mapping.action}[/cyan]"
                )

                # Rehydrate the registration by RE-RUNNING the ingest gate. The
                # stash is buyer data that has sat in JSONB, possibly across a
                # deploy, possibly written by a producer that stores the wire
                # shape directly — so it is parsed by the one gate, never
                # re-plucked here into loose strings. That re-pluck is what let
                # an HMAC registration resolve to Unauthenticated and go out
                # unsigned if any producer's shape drifted.
                cfg_dict = (step.request_data or {}).get("push_notification_config") or {}
                if not str(cfg_dict.get("url") or "").strip():
                    console.print("[red]No push notification URL present; skipping webhook[/red]")
                    continue

                try:
                    push_notification_config = ValidatedWebhookRegistration.from_stash(cfg_dict)
                except AdCPValidationError as exc:
                    # FAIL CLOSED: this runs inside a status update. A stashed
                    # config that no longer passes the gate must cost the
                    # webhook, never the status transition.
                    #
                    # logger.error, NOT console.print, and that is load-bearing
                    # rather than tidiness. This refusal produces no
                    # WebhookDeliveryOutcome and no delivery-log row — the
                    # outcome type has exactly one producer, the egress seam,
                    # and this path never reaches it. With no durable record and
                    # no migration for the rows this affects, THIS LINE IS THE
                    # ONLY SURFACE the refusal has, so it must be enumerable
                    # from the logs: an operator has to be able to list which
                    # buyers stopped receiving webhooks and why.
                    #
                    # The refusal's STRUCTURED facts, and neither ``message`` nor
                    # ``internal_detail``. Post-ADR-010 an ``AdCPSalesAgentError``'s
                    # ``message`` is a read-only property over ``CODE_TABLE`` — a
                    # function of the CODE, not of the raise site — so it reads
                    # "Request validation failed" for every stash refusal alike and
                    # names nothing an operator can act on. ``internal_detail`` is
                    # worse than useless HERE: ``from_stash`` puts pydantic's own
                    # ``ValidationError`` there, whose text renders ``input_value=``
                    # — the BUYER'S CREDENTIAL — into this log line whenever the
                    # objection is about ``credentials``, and names no scheme at all
                    # unless the objection happened to be about ``schemes``.
                    #
                    # The two facts that make the affected rows enumerable are
                    # carried as VALUES by the refusal itself: ``field`` names the
                    # sub-field at fault, and ``details.rejected_value`` holds the
                    # stored scheme(s) — the pin's canonical rejection key, written
                    # by ``from_stash``'s "NAME THE SCHEME" branch
                    # (``webhooks/registration.py``) precisely so the name does not
                    # have to ride buyer-facing text.
                    #
                    # ``getattr`` rather than a branch, by the same idiom as
                    # ``operator_mcp._operator_cause``: a refusal may carry no details
                    # at all (the missing-URL branch), and nothing here may raise
                    # inside an error-handling path. A detail-less refusal still logs
                    # a whole sentence naming its field.
                    field = exc.field or "push_notification_config"
                    stored_schemes = getattr(exc.details, "rejected_value", None)
                    cause = f"{field} was refused" + (f"; stored scheme(s): {stored_schemes}" if stored_schemes else "")
                    stash_context = getattr(step, "context", None)
                    logger.error(
                        "Stashed push notification config is not deliverable (%s); "
                        "skipping webhook (tenant=%s, principal=%s, step=%s)",
                        cause,
                        tenant_id or getattr(stash_context, "tenant_id", None),
                        getattr(stash_context, "principal_id", None),
                        getattr(step, "step_id", None),
                    )
                    continue

                # Derive principal/tenant from the step context if available
                context_obj = getattr(step, "context", None)
                derived_tenant_id = tenant_id or (getattr(context_obj, "tenant_id", None))
                derived_principal_id = getattr(context_obj, "principal_id", None)

                service = get_protocol_webhook_service()

                safe_webhook_url = webhook_url_for_log(push_notification_config.url)
                console.print(
                    f"[cyan]📤 Sending webhook to {safe_webhook_url} for {mapping.object_type} {mapping.object_id}[/cyan]"
                )

                # Build webhook payload based on protocol type.
                # task_type_str is the ORIGINAL action label — it keys the
                # delivery-webhook guards + audit log and must NOT be rewritten
                # by the SDK fallback . wire_task_type is the
                # validated COPY passed to the SDK payload builder.
                task_type_str = step.tool_name or mapping.action or "unknown"
                try:
                    status_enum = GeneratedTaskStatus(new_status)
                except ValueError:
                    status_enum = GeneratedTaskStatus.unknown

                # The ORIGINAL task_type_str reaches the context and the guards
                # that key on it; the SDK payload gets validate_webhook_task_type's
                # coerced COPY, inside notify() (salesagent-yi3s).
                webhook_task = WebhookTaskContext(
                    task_id=context.task_id or step.step_id,
                    task_type=task_type_str,
                    tenant_id=derived_tenant_id,
                    principal_id=derived_principal_id,
                    media_buy_id=None,
                    sequence_number=1,
                    notification_type=None,
                )

                try:
                    # If we're already in an event loop, schedule the send; otherwise run it directly
                    try:
                        loop = asyncio.get_running_loop()
                        task = loop.create_task(
                            service.notify(
                                push_notification_config,
                                task=webhook_task,
                                status=status_enum,
                                result=step.response_data or {},
                            )
                        )

                        def _log_task_result(
                            t: asyncio.Task,
                            raw_url: str = push_notification_config.url,
                            safe_url: str = safe_webhook_url,
                            tenant_id_for_log: str | None = derived_tenant_id,
                            principal_id_for_log: str | None = derived_principal_id,
                            step_id_for_log: str | None = step.step_id,
                        ) -> None:
                            # Runs AFTER pin_task's discard (see pin_task
                            # docstring), so this log-and-swallow can't hold
                            # the strong ref past completion.
                            # Pass raw URL — _log_webhook_send_outcome owns sanitize.
                            try:
                                _log_webhook_send_outcome(raw_url, t.result())
                            except AdCPSalesAgentError as refusal:
                                # THE ASYNC ARM of the same refusal the inline arm
                                # handles below. The envelope is built inside
                                # ``notify``, which on this branch runs in the
                                # scheduled task — so a deliberate refusal surfaces
                                # HERE, at ``t.result()``, not at the ``create_task``
                                # call. Until this arm existed it fell into the
                                # ``except Exception`` beneath it and was printed as
                                # "Webhook failed", indistinguishable from a dropped
                                # socket and with no enumerable record.
                                _log_webhook_refusal(
                                    refusal,
                                    config_url=raw_url,
                                    tenant_id=tenant_id_for_log,
                                    principal_id=principal_id_for_log,
                                    step_id=step_id_for_log,
                                )
                            except Exception as e:
                                console.print(f"[red]❌ Webhook failed for {safe_url}: {str(e)}[/red]")

                        # Strong-ref pin against asyncio's weak-ref task
                        # tracker; discard runs before _log_task_result.
                        pin_task(task, on_done=_log_task_result)
                    except RuntimeError:
                        # No running loop; safe to run synchronously
                        sent = asyncio.run(
                            service.notify(
                                push_notification_config,
                                task=webhook_task,
                                status=status_enum,
                                result=step.response_data or {},
                            )
                        )
                        _log_webhook_send_outcome(push_notification_config.url, sent)

                except OutboundError as e:
                    # The seam's two failure classes (OutboundRequestBlocked /
                    # OutboundDeliveryFailed) replaced the requests exceptions
                    # this used to catch — including the separate Timeout branch,
                    # which was a property of requests' taxonomy and has no
                    # counterpart here (a timeout arrives as
                    # OutboundDeliveryFailed with http_status=None, and its
                    # str() carries the attempt count). The send_notification
                    # path cannot raise these any more — it catches them and
                    # returns False, which is exactly why
                    # _log_webhook_send_outcome must never read False as
                    # success. Kept as a safety net; the URL is sanitized to
                    # scheme://host/path for the log (AdCP L1 SSRF log hygiene).
                    console.print(f"[red]❌ Webhook failed for {safe_webhook_url}: {str(e)}[/red]")

                except AdCPSalesAgentError as refusal:
                    # A SELLER'S REFUSAL, told apart from a failure to send, and that
                    # separation is what narrows the ``except Exception`` below to the
                    # thing it was written for: "Don't fail the workflow update if
                    # notifications fail". Until this arm existed that handler also
                    # absorbed every deliberate refusal raised under the send — above
                    # all the one envelope builder's missing-``operation_id`` refusal,
                    # which it printed as "Error sending push notifications" with a
                    # traceback, to stdout, with no enumerable record anywhere. A buyer
                    # whose registration carried no correlation id therefore got
                    # permanent silence and the seller's own reason went to a console.
                    #
                    # The registration gate now refuses such a registration at ingest
                    # (``webhooks/registration.py``, L3/webhooks.mdx :141), so a NEW one
                    # cannot reach here. This arm is what rows written before that gate
                    # get: ``from_stash`` deliberately does not re-validate a stored
                    # document, so an old row still arrives, and there is no buyer left
                    # to answer — which makes an enumerable operator record the only
                    # honest surface the refusal has. ``_log_webhook_refusal`` writes
                    # it, shared with the async arm above so the two cannot drift.
                    _log_webhook_refusal(
                        refusal,
                        config_url=push_notification_config.url,
                        tenant_id=derived_tenant_id,
                        principal_id=derived_principal_id,
                        step_id=step.step_id,
                    )

        except Exception as e:
            console.print(f"[red]Error sending push notifications: {e}[/red]")
            # Don't fail the workflow update if notifications fail
            import traceback

            traceback.print_exc()


# Singleton instance getter for compatibility
_context_manager_instance = None


def get_context_manager() -> ContextManager:
    """Get or create singleton ContextManager instance."""
    global _context_manager_instance
    if _context_manager_instance is None:
        _context_manager_instance = ContextManager()
    return _context_manager_instance
