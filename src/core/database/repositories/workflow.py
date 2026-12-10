"""Workflow repository — tenant-scoped data access for workflow step tables.

Covers three ORM models:
- WorkflowStep: individual steps/tasks in a workflow
- ObjectWorkflowMapping: maps workflow steps to business objects
- Context (DBContext): conversation tracker for async operations

Core invariant: every query includes tenant_id in the WHERE clause (via Context join).
The tenant_id is set at construction time and injected into all queries automatically.

Write methods add objects to the session but never commit — the caller (or UoW)
handles commit/rollback at the boundary.

"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from typing import cast as type_cast

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, SQLColumnExpression, case, func, literal, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, selectinload

from src.core.database.jsonb_append import jsonb_list_append
from src.core.database.models import Context as DBContext
from src.core.database.models import MediaBuy, ObjectWorkflowMapping, Principal, WorkflowStep
from src.core.database.repositories.base import Repository
from src.core.errors.details import EntityRefDetails
from src.core.operator_errors import WorkflowStepNotFound

if TYPE_CHECKING:
    from src.core.adapter_types import Placement


def workflow_result_data(response_obj: BaseModel, request_obj: BaseModel | None = None) -> dict[str, Any]:
    """The result document shared by standalone audit and caller-owned writes."""
    data = response_obj.model_dump(mode="json")
    if request_obj is not None:
        data["request_data"] = request_obj.model_dump(mode="json")
    return data


def get_context(session: Session, context_id: str) -> DBContext | None:
    """Resolve the legacy manager's globally unique context ID."""
    return session.scalars(select(DBContext).filter_by(context_id=context_id)).first()


def update_activity(session: Session, context_id: str) -> None:
    """Update a context in the standalone operation's transaction."""
    context = get_context(session, context_id)
    if context is not None:
        context.last_activity_at = datetime.now(UTC)


def load_workflow_step(session: Session, step_id: str, *, tenant_id: str | None = None) -> WorkflowStep | None:
    """Load the context and business mappings used to publish the committed result."""
    stmt = (
        select(WorkflowStep)
        .filter_by(step_id=step_id)
        .options(selectinload(WorkflowStep.object_mappings), selectinload(WorkflowStep.context))
    )
    if tenant_id:
        stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
    return session.scalars(stmt).first()


def update_workflow_step(
    session: Session,
    step_id: str,
    status: str | None = None,
    response_data: BaseModel | dict[str, Any] | None = None,
    error_message: str | None = None,
    transaction_details: dict[str, Any] | None = None,
    add_comment: dict[str, str] | None = None,
    tenant_id: str | None = None,
) -> WorkflowStep | None:
    """Update and load the values the manager's post-commit notifier consumes."""
    if isinstance(response_data, BaseModel):
        response_data = response_data.model_dump(mode="json")
    step = load_workflow_step(session, step_id, tenant_id=tenant_id)
    if step is None:
        return None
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
        append_step_comment(
            session,
            step_id,
            user=add_comment.get("user", "system"),
            text=add_comment.get("text", add_comment.get("comment", "")),
            tenant_id=tenant_id,
        )
        session.refresh(step, attribute_names=["comments"])
    return step


def get_pending_steps(
    session: Session,
    owner: str | None = None,
    assigned_to: str | None = None,
    tenant_id: str | None = None,
) -> list[WorkflowStep]:
    """Read the legacy operator queue, preserving its optional tenant scope."""
    stmt = select(WorkflowStep).where(WorkflowStep.status.in_(["pending", "requires_approval"]))
    if tenant_id:
        stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
    if owner:
        stmt = stmt.where(WorkflowStep.owner == owner)
    if assigned_to:
        stmt = stmt.where(WorkflowStep.assigned_to == assigned_to)
    return list(session.scalars(stmt).all())


def get_object_lifecycle(
    session: Session, object_type: str, object_id: str, tenant_id: str | None = None
) -> list[dict[str, Any]]:
    """Materialize an object's workflow history before its session closes."""
    stmt = (
        select(ObjectWorkflowMapping)
        .join(WorkflowStep)
        .where(ObjectWorkflowMapping.object_type == object_type, ObjectWorkflowMapping.object_id == object_id)
        .order_by(ObjectWorkflowMapping.created_at)
    )
    if tenant_id:
        stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
    lifecycle = []
    for mapping in session.scalars(stmt).all():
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


def add_message(session: Session, context_id: str, role: str, content: str) -> None:
    """Append atomically, on the standalone operation's transaction."""
    entry = func.jsonb_build_object(
        "role", literal(role), "content", literal(content), "timestamp", literal(datetime.now(UTC).isoformat())
    )
    session.execute(
        update(DBContext)
        .where(DBContext.context_id == context_id)
        .values(
            conversation_history=jsonb_list_append(DBContext.conversation_history, entry),
            last_activity_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )


def get_context_status(session: Session, context_id: str) -> dict[str, Any]:
    """Derive the legacy context summary from its current workflow steps."""
    steps = session.scalars(select(WorkflowStep).filter_by(context_id=context_id)).all()
    if not steps:
        return {"status": "no_steps", "summary": "No workflow steps created"}
    status_counts = {"pending": 0, "in_progress": 0, "requires_approval": 0, "completed": 0, "failed": 0}
    for step in steps:
        if step.status in status_counts:
            status_counts[step.status] += 1
    if status_counts["failed"] > 0:
        overall_status = "has_failures"
    elif status_counts["requires_approval"] > 0:
        overall_status = "awaiting_approval"
    elif status_counts["pending"] > 0 or status_counts["in_progress"] > 0:
        overall_status = "pending_steps"
    else:
        overall_status = "all_completed"
    return {"status": overall_status, "counts": status_counts, "total_steps": len(steps)}


def get_contexts_for_principal(session: Session, tenant_id: str, principal_id: str, limit: int = 10) -> list[DBContext]:
    """Read recent contexts for the explicitly named tenant and principal."""
    stmt = (
        select(DBContext)
        .filter_by(tenant_id=tenant_id, principal_id=principal_id)
        .order_by(DBContext.last_activity_at.desc())
        .limit(limit)
    )
    return list(session.scalars(stmt).all())


def link_workflow_to_object(
    session: Session,
    step_id: str,
    object_type: str,
    object_id: str,
    action: str | None = None,
    tenant_id: str | None = None,
) -> None:
    """Link an existing step within the legacy caller's optional tenant scope."""
    stmt = select(WorkflowStep).filter_by(step_id=step_id)
    if tenant_id:
        stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
    step = session.scalars(stmt).first()
    if step is not None:
        session.add(
            ObjectWorkflowMapping(
                object_type=object_type,
                object_id=object_id,
                step_id=step_id,
                action=action or step.step_type,
                created_at=datetime.now(UTC),
            )
        )


def build_context(
    session: Session,
    *,
    tenant_id: str,
    principal_id: str,
    initial_conversation: list[dict[str, Any]] | None = None,
) -> DBContext:
    """Construct a :class:`Context` row and add it to ``session``.

    The single construction site for a context row. Does NOT commit — the
    caller (a repository delegate, or ``ContextManager`` which keeps its own
    commit/refresh/expunge behaviour) owns the transaction boundary.

    issue: #2002
    """
    context = DBContext(
        context_id=f"ctx_{uuid.uuid4().hex[:12]}",
        tenant_id=tenant_id,
        principal_id=principal_id,
        conversation_history=initial_conversation or [],
        last_activity_at=datetime.now(UTC),
    )
    session.add(context)
    return context


def build_workflow_step(
    session: Session,
    *,
    step_id: str | None = None,
    context_id: str,
    step_type: str,
    owner: str,
    status: str = "pending",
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
    """Construct a :class:`WorkflowStep` (+ any mappings) and add to ``session``.

    The single construction site for a workflow step row: the Pydantic
    boundary serialization, the ``request_metadata`` merge, the comments
    seeding and the ``completed_at`` rule all live here so that
    ``ContextManager`` and the repository cannot drift apart.

    ``step_id`` is generated here and returned on the instance, so a caller
    can pass it to :meth:`WorkflowRepository.add_mapping` with no read-back
    (a read-back would force a flush the caller may not want yet).

    Does NOT commit.

    issue: #2002
    """
    # Serialize Pydantic models at the DB boundary.
    from pydantic import BaseModel

    if isinstance(request_data, BaseModel):
        request_data = request_data.model_dump(mode="json")
    if request_metadata and request_data is not None:
        request_data.update(request_metadata)

    comments: list[dict[str, Any]] = []
    if initial_comment:
        comments.append({"user": "system", "timestamp": datetime.now(UTC).isoformat(), "text": initial_comment})

    step = WorkflowStep(
        step_id=step_id if step_id is not None else f"step_{uuid.uuid4().hex[:12]}",
        context_id=context_id,
        step_type=step_type,
        owner=owner,
        status=status,
        tool_name=tool_name,
        request_data=request_data if request_data is not None else {},
        response_data=response_data if response_data is not None else {},
        assigned_to=assigned_to,
        error_message=error_message,
        transaction_details=transaction_details if transaction_details is not None else {},
        comments=comments,
        created_at=datetime.now(UTC),
    )
    if status == "completed":
        step.completed_at = datetime.now(UTC)

    session.add(step)

    if object_mappings:
        for mapping in object_mappings:
            session.add(
                ObjectWorkflowMapping(
                    object_type=mapping["object_type"],
                    object_id=mapping["object_id"],
                    step_id=step.step_id,
                    action=mapping.get("action", step_type),
                    created_at=datetime.now(UTC),
                )
            )

    return step


def append_step_comment(
    session: Session,
    step_id: str,
    *,
    user: str,
    text: str,
    tenant_id: str | None = None,
) -> int:
    """Atomically append a CommentModel-shaped comment to ``WorkflowStep.comments``.

    Single-statement JSONB append: concurrent comments serialize on the row
    lock instead of erasing each other (the old whole-list read-modify-write
    lost updates — salesagent-pgqs). The comment carries the canonical
    ``user``/``timestamp``/``text`` shape from ``CommentModel``
    (src/core/json_validators.py).

    ``tenant_id`` scopes the update through the Context join (DBContext) when
    the caller acts on behalf of a tenant; ``None`` is for trusted internal
    callers that hold a bare step_id. Returns the number of rows updated
    (0 = step missing, or not in this tenant).
    """
    elem = func.jsonb_build_object(
        "user",
        literal(user),
        "timestamp",
        literal(datetime.now(UTC).isoformat()),
        "text",
        literal(text),
    )
    stmt = (
        update(WorkflowStep)
        .where(WorkflowStep.step_id == step_id)
        .values(comments=jsonb_list_append(WorkflowStep.comments, elem))
        .execution_options(synchronize_session=False)
    )
    if tenant_id is not None:
        stmt = stmt.where(
            WorkflowStep.context_id.in_(select(DBContext.context_id).where(DBContext.tenant_id == tenant_id))
        )
    return type_cast("CursorResult[Any]", session.execute(stmt)).rowcount


@dataclass(frozen=True)
class StepOrder:
    """How :meth:`WorkflowRepository.list_by_tenant` orders steps.

    ``labels`` orders a categorical column by the label each stored value carries instead of
    by the stored value itself, and a value with no label sorts as ``unlabelled``. That is how
    a caller speaking another vocabulary (list_tasks speaks the AdCP task status and task
    type) gets rows in ITS order while this repository keeps knowing only what it stores.

    ``updated_at`` is ``completed_at`` when the step finished, else ``created_at``: the step
    table has no update column, and this is the same instant list_tasks reports.
    Ties break on ``step_id`` so a page boundary is stable.
    """

    column: Literal["created_at", "updated_at", "status", "tool_name"] = "created_at"
    descending: bool = True
    labels: Mapping[str, str] | None = None
    unlabelled: str = ""

    def clauses(self) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
        columns: dict[str, SQLColumnExpression[Any]] = {
            "created_at": WorkflowStep.created_at,
            "updated_at": func.coalesce(WorkflowStep.completed_at, WorkflowStep.created_at),
            "status": WorkflowStep.status,
            "tool_name": WorkflowStep.tool_name,
        }
        key = columns[self.column]
        if self.labels is not None:
            key = case(dict(self.labels), value=key, else_=self.unlabelled)
        return (key.desc() if self.descending else key.asc()), WorkflowStep.step_id.asc()


_NEWEST_FIRST = StepOrder()


class WorkflowRepository(Repository):
    """Tenant-scoped data access for WorkflowStep and ObjectWorkflowMapping.

    All queries filter by tenant_id (via Context join) automatically. Write
    methods modify the session but never commit — the Unit of Work handles that.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = WorkflowStepNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # WorkflowStep reads
    # ------------------------------------------------------------------

    def append_comment(self, step_id: str, *, user: str, text: str) -> int:
        """Atomically append a comment to a step within the tenant.

        Delegates to :func:`append_step_comment` with this repository's tenant
        scope (Context join via DBContext). Returns rows updated.
        """
        return append_step_comment(self._session, step_id, user=user, text=text, tenant_id=self._tenant_id)

    def get_by_step_id(self, step_id: str, principal_id: str | None = None) -> WorkflowStep | None:
        """Get a workflow step by its ID within the tenant, optionally within a principal.

        ``principal_id`` narrows the lookup to the tasks that principal owns. It is OPTIONAL
        rather than required because the two internal callers must NOT be narrowed: the
        ``get_step_by_id`` alias serves admin/service callers acting as the publisher, and
        ``update_step_status`` is the system completing a task it does not own. Defaulting to
        None leaves both exactly as they were.

        The BUYER-facing path passes it, and must:
        protocol/get-task-status-status-request.json (AdCP) says "Sellers MUST return
        REFERENCE_NOT_FOUND for a task_id that exists only under a different account or
        principal", and the get_products_async storyboard grades it
        (step get_products_task_status_wrong_account, "Sellers MUST NOT reveal whether the
        task exists under another account or principal"). Tenant scoping alone let any
        authenticated principal read another principal's task in the same tenant, including
        its request_data and response_data (salesagent-prkv.85).
        """
        conditions = [
            WorkflowStep.step_id == step_id,
            DBContext.tenant_id == self._tenant_id,
        ]
        if principal_id is not None:
            conditions.append(DBContext.principal_id == principal_id)
        return self._session.scalars(select(WorkflowStep).join(DBContext).where(*conditions)).first()

    def get_by_step_id_or_raise(self, step_id: str, principal_id: str | None = None) -> WorkflowStep:
        """Get a workflow step by ID or raise ``AdCPTaskNotFoundError``.

        Collapses the task fetch-and-raise guard shared by get_task_status/complete_task.
        No ``context`` parameter by design: those tools carry the FastMCP transport
        ``Context``, not an AdCP ``ContextObject``, so the task not-found envelope
        stays context-less rather than echoing a transport object into a repository.

        ``principal_id`` narrows the lookup (see :meth:`get_by_step_id`). The error it
        raises is already the one the spec asks for -- AdCPTaskNotFoundError emits
        REFERENCE_NOT_FOUND -- and it is identical whether the task is absent or owned by
        someone else, which is what "MUST NOT reveal whether the task exists under another
        account or principal" requires.
        """
        step = self.get_by_step_id(step_id, principal_id=principal_id)
        if step is None:
            from src.core.exceptions import AdCPTaskNotFoundError

            raise AdCPTaskNotFoundError(details=EntityRefDetails(step_id=step_id))
        return step

    def list_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
        principal_id: str | None = None,
        order: StepOrder = _NEWEST_FIRST,
    ) -> list[WorkflowStep]:
        """List workflow steps for the tenant, with optional filters.

        Args:
            statuses: Keep steps whose stored status is one of these. An EMPTY collection
                matches nothing, which is the answer to a filter naming only values this
                seller never stores; ``None`` is "not filtered".
            tool_names: Keep steps whose ``tool_name`` is one of these; same empty rule.
            step_ids: Keep steps with one of these ids; same empty rule.
            object_type: Filter by associated object type (e.g., "media_buy").
            object_id: Filter by specific object ID (requires object_type).
            offset: Number of steps to skip.
            limit: Maximum number of steps to return.
            principal_id: Narrow to one principal's tasks. The BUYER-facing caller
                (list_tasks) passes it; the publisher-facing admin views do not, which is
                why it is optional. See :meth:`get_by_step_id` for the obligation.
            order: The ordering; newest first by default.
        """
        stmt = self._filtered_steps(
            statuses=statuses,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
        )
        stmt = stmt.order_by(*order.clauses()).offset(offset).limit(limit)
        return list(self._session.scalars(stmt).all())

    def count_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        principal_id: str | None = None,
    ) -> int:
        """Count workflow steps matching the given filters.

        Uses the same filter logic as list_by_tenant but returns only the count. The two
        MUST be narrowed together: a count over the tenant beside a page scoped to one
        principal reports how many tasks the OTHER principals have, which is the same
        disclosure by arithmetic. One statement builder serves both, so they cannot drift.
        """
        stmt = self._filtered_steps(
            statuses=statuses,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
        )
        result = self._session.scalar(select(func.count()).select_from(stmt.subquery()))
        return result or 0

    def _filtered_steps(
        self,
        *,
        statuses: Collection[str] | None,
        tool_names: Collection[str] | None,
        step_ids: Collection[str] | None,
        object_type: str | None,
        object_id: str | None,
        principal_id: str | None,
    ) -> Select[tuple[WorkflowStep]]:
        """The tenant-scoped step selection both :meth:`list_by_tenant` and :meth:`count_by_tenant` read."""
        stmt = select(WorkflowStep).join(DBContext).where(DBContext.tenant_id == self._tenant_id)

        if principal_id is not None:
            stmt = stmt.where(DBContext.principal_id == principal_id)
        if statuses is not None:
            stmt = stmt.where(WorkflowStep.status.in_(list(statuses)))
        if tool_names is not None:
            stmt = stmt.where(WorkflowStep.tool_name.in_(list(tool_names)))
        if step_ids is not None:
            stmt = stmt.where(WorkflowStep.step_id.in_(list(step_ids)))

        if object_type and object_id:
            stmt = stmt.join(ObjectWorkflowMapping).where(
                ObjectWorkflowMapping.object_type == object_type,
                ObjectWorkflowMapping.object_id == object_id,
            )
        elif object_type:
            stmt = stmt.join(ObjectWorkflowMapping).where(
                ObjectWorkflowMapping.object_type == object_type,
            )
        return stmt

    # ------------------------------------------------------------------
    # ObjectWorkflowMapping reads
    # ------------------------------------------------------------------

    def record_unreleased_placements(self, step_id: str, outstanding: Sequence[Placement]) -> None:
        """Keep all uncertain vendor IDs, including conflicting orders for the same connection."""
        step = self.get_by_step_id_or_raise(step_id)
        step.transaction_details = {
            **(step.transaction_details or {}),
            "unreleased_placements": [placement.model_dump(mode="json") for placement in outstanding],
        }

    def get_booking_approval(
        self, media_buy_id: str, principal_id: str, *, account_id: str | None = None
    ) -> WorkflowStep | None:
        """The create approval mapped to this buy, independent of later updates and activation tasks."""
        statement = (
            select(WorkflowStep)
            .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
            .join(ObjectWorkflowMapping, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
            .where(
                DBContext.tenant_id == self._tenant_id,
                DBContext.principal_id == principal_id,
                WorkflowStep.tool_name == "create_media_buy",
                ObjectWorkflowMapping.object_type == "media_buy",
                ObjectWorkflowMapping.object_id == media_buy_id,
                ObjectWorkflowMapping.action == "create",
            )
        )
        if account_id is not None:
            statement = statement.join(MediaBuy, MediaBuy.media_buy_id == ObjectWorkflowMapping.object_id).where(
                MediaBuy.tenant_id == self._tenant_id,
                MediaBuy.principal_id == principal_id,
                MediaBuy.account_id == account_id,
            )
        return self._session.scalars(statement).unique().one_or_none()

    def get_latest_mapping_for_object(self, object_type: str, object_id: str) -> ObjectWorkflowMapping | None:
        """Get the most recent workflow mapping for a specific object within the tenant."""
        return self._session.scalars(
            select(ObjectWorkflowMapping)
            .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
            .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
            .where(
                ObjectWorkflowMapping.object_type == object_type,
                ObjectWorkflowMapping.object_id == object_id,
                DBContext.tenant_id == self._tenant_id,
            )
            .order_by(ObjectWorkflowMapping.created_at.desc())
        ).first()

    def get_step_by_id(self, step_id: str) -> WorkflowStep | None:
        """Alias of :meth:`get_by_step_id` (identical tenant-scoped lookup).

        Retained for the admin/service callers that use this name; delegates so
        the query lives in exactly one place.
        """
        return self.get_by_step_id(step_id)

    def get_mappings_for_step(self, step_id: str) -> list[ObjectWorkflowMapping]:
        """Get all object mappings for a workflow step within the tenant."""
        return list(
            self._session.scalars(
                select(ObjectWorkflowMapping)
                .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
                .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
                .where(
                    ObjectWorkflowMapping.step_id == step_id,
                    DBContext.tenant_id == self._tenant_id,
                )
            ).all()
        )

    def get_all_steps(self, *, limit: int | None = None) -> list[WorkflowStep]:
        """Get all workflow steps for this tenant, newest first."""
        stmt = (
            select(WorkflowStep)
            .join(DBContext)
            .where(DBContext.tenant_id == self._tenant_id)
            .order_by(WorkflowStep.created_at.desc())
        )
        if limit:
            stmt = stmt.limit(limit)
        return list(self._session.scalars(stmt).all())

    # ------------------------------------------------------------------
    # The pending policy review queue (admin policy page)
    # ------------------------------------------------------------------

    def _pending_policy_reviews(self) -> Select[tuple[WorkflowStep]]:
        """The one definition of the queue: this tenant's ``policy_review`` steps still ``pending``.

        The policy page lists exactly these and the review route settles exactly these, so
        media buy, creative and ad server steps (each with its own decision route) stay out.
        """
        return (
            select(WorkflowStep)
            .join(DBContext)
            .where(
                DBContext.tenant_id == self._tenant_id,
                WorkflowStep.step_type == "policy_review",
                WorkflowStep.status == "pending",
            )
        )

    def list_pending_policy_reviews(self) -> list[WorkflowStep]:
        """The queue, newest first."""
        return list(self._session.scalars(self._pending_policy_reviews().order_by(WorkflowStep.created_at.desc())))

    def get_pending_policy_review(self, step_id: str) -> WorkflowStep | None:
        """Step *step_id* if it is in the queue, else None."""
        return self._session.scalars(self._pending_policy_reviews().where(WorkflowStep.step_id == step_id)).first()

    def settle_pending_policy_review(self, step_id: str, *, approved: bool, notes: str) -> bool:
        """Approve or reject step *step_id* if it is still in the queue; True if this call settled it.

        One conditional UPDATE, so of two reviewers deciding the same step only the first
        changes it; the second matches no row and gets False.
        """
        in_queue = self._pending_policy_reviews().where(WorkflowStep.step_id == step_id)
        stmt = (
            update(WorkflowStep)
            .where(WorkflowStep.step_id.in_(in_queue.with_only_columns(WorkflowStep.step_id)))
            .values(
                status="completed" if approved else "failed",
                response_data={"approved": approved, "notes": notes},
                completed_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        return type_cast("CursorResult[Any]", self._session.execute(stmt)).rowcount == 1

    # ------------------------------------------------------------------
    # Context / WorkflowStep writes (no-commit; the UoW owns the boundary)
    # ------------------------------------------------------------------

    def create_context(
        self,
        *,
        principal_id: str,
        initial_conversation: list[dict[str, Any]] | None = None,
    ) -> DBContext:
        """Create a Context row inside the caller's transaction.

        Takes NO ``tenant_id``: it uses ``self._tenant_id``, so a caller
        cannot name another tenant's context. Does NOT commit.

        issue: #2002
        """
        return build_context(
            self._session,
            tenant_id=self._tenant_id,
            principal_id=principal_id,
            initial_conversation=initial_conversation,
        )

    def create_step(
        self,
        *,
        persistent_context: DBContext,
        **fields: Any,
    ) -> WorkflowStep:
        """Create a WorkflowStep row inside the caller's transaction.

        ``fields`` are forwarded verbatim to :func:`build_workflow_step`,
        which owns their names, defaults and types. This delegate deliberately
        does NOT re-enumerate them: doing so duplicated the twelve-parameter
        forwarding list that ``ContextManager.create_workflow_step`` already
        has, which the DRY ratchet (pylint R0801) correctly rejects.

        Takes the Context INSTANCE, never a bare ``context_id`` string. That
        is a correctness requirement, not a convenience: this method is the
        shared construction seam for call sites where the context id is
        BUYER-SUPPLIED (salesagent-n4vxk, salesagent-ft58z), and
        ``ContextManager.get_context`` resolves a context by id with NO tenant
        predicate. ``test_architecture_workflow_tenant_isolation.py`` matches
        only ``select()``/``session.get()`` and so cannot catch a
        construct-and-add write. Requiring the instance forces a caller
        holding a raw id to resolve it through a tenant-scoped read first.

        Raises ValueError if the context belongs to another tenant — it does
        not log-and-continue, because a cross-tenant write is not a
        degraded-service case.

        Does NOT commit.

        issue: #2002
        """
        if persistent_context.tenant_id != self._tenant_id:
            raise ValueError(
                f"Context {persistent_context.context_id} belongs to tenant {persistent_context.tenant_id}, "
                f"not {self._tenant_id} — refusing to attach a workflow step across tenants"
            )
        return build_workflow_step(self._session, context_id=persistent_context.context_id, **fields)

    def create_adapter_step(self, *, principal_id: str, step_prefix: str, **fields: Any) -> WorkflowStep:
        """An adapter's legacy task and context on the caller's transaction.

        Preserve the legacy nine-character ids while sharing all row builders.
        The new context is this repository's tenant, never a caller-supplied id.
        """
        context = self.create_context(principal_id=principal_id)
        return self.create_step(persistent_context=context, step_id=f"{step_prefix}{uuid.uuid4().hex[:8]}", **fields)

    # ------------------------------------------------------------------
    # ObjectWorkflowMapping writes
    # ------------------------------------------------------------------

    def add_mapping(
        self,
        *,
        step_id: str,
        object_type: str,
        object_id: str,
        action: str,
    ) -> ObjectWorkflowMapping:
        """Create and add an ObjectWorkflowMapping to the session.

        Does NOT commit — the caller (or UoW) handles that.
        """
        mapping = ObjectWorkflowMapping(
            step_id=step_id,
            object_type=object_type,
            object_id=object_id,
            action=action,
        )
        self._session.add(mapping)
        return mapping

    # ------------------------------------------------------------------
    # Principal reads (for audit logging)
    # ------------------------------------------------------------------

    def get_principal_name(self, principal_id: str) -> str | None:
        """Look up a principal's display name within the tenant.

        Returns the name string, or None if the principal is not found.
        """
        principal = self._session.scalars(
            select(Principal).filter_by(
                tenant_id=self._tenant_id,
                principal_id=principal_id,
            )
        ).first()
        return principal.name if principal else None

    # ------------------------------------------------------------------
    # WorkflowStep writes
    # ------------------------------------------------------------------

    def record_result(
        self,
        step_id: str,
        response_obj: BaseModel,
        *,
        status: str = "completed",
        error_message: str | None = None,
        add_comment: dict[str, str] | None = None,
        request_obj: BaseModel | None = None,
        transaction_details: dict[str, Any] | None = None,
    ) -> None:
        """Store an initial result on the caller's transaction, without emitting a webhook.

        Initial completed/submitted responses are not later task status changes
        (webhooks.mdx, When webhooks fire). Standalone later completions retain
        their existing notification path in ContextManager.
        """
        update_workflow_step(
            self._session,
            step_id,
            status=status,
            response_data=workflow_result_data(response_obj, request_obj),
            error_message=error_message,
            add_comment=add_comment,
            tenant_id=self._tenant_id,
            transaction_details=transaction_details,
        )

    def update_status(
        self,
        step_id: str,
        *,
        status: str,
        completed_at: datetime | None = None,
        response_data: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> WorkflowStep | None:
        """Update the status of a workflow step.

        Returns the updated step, or None if not found.
        Does NOT commit — the caller handles that.
        """
        step = self.get_by_step_id(step_id)
        if step is None:
            return None

        step.status = status
        if completed_at is not None:
            step.completed_at = completed_at
        if response_data is not None:
            step.response_data = response_data
        if error_message is not None:
            step.error_message = error_message
        elif status == "completed":
            # Clear error message on successful completion
            step.error_message = None

        self._session.flush()
        return step
