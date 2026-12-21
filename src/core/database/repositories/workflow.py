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
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, overload
from typing import cast as type_cast

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, SQLColumnExpression, and_, case, func, literal, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, selectinload

from src.core.database.jsonb_append import jsonb_list_append
from src.core.database.models import Context as DBContext
from src.core.database.models import MediaBuy, ObjectWorkflowMapping, Principal, WorkflowStep
from src.core.database.repositories.base import Repository
from src.core.database.repositories.idempotency_attempt import IdempotencyAttemptRepository
from src.core.errors.details import EntityRefDetails
from src.core.operator_errors import WorkflowStepNotFound

ACCOUNT_SCOPE_ACTION = "account_scope"
INCOMPLETE_TASK_STATUSES = frozenset({"pending", "in_progress", "requires_approval"})
_INITIAL_RESPONSE_STATUS = "adcp_initial_response_status"


def has_pending_initial_response(step: WorkflowStep) -> bool:
    """Only a recorded initial pending response permits later task notifications.

    Unknown historical rows remain available to trusted internal readers, but do
    not acquire a buyer task lifecycle by inference from mutable workflow state.
    Delivery-report and account notification channels do not use this predicate.
    """
    details = step.transaction_details
    return isinstance(details, dict) and details.get(_INITIAL_RESPONSE_STATUS) in ("submitted", "working")


def workflow_result_data(response_obj: BaseModel, request_obj: BaseModel | None = None) -> dict[str, Any]:
    """The result document shared by standalone audit and caller-owned writes."""
    data = response_obj.model_dump(mode="json")
    if request_obj is not None:
        data["request_data"] = request_obj.model_dump(mode="json")
    return data


def load_workflow_step(session: Session, step_id: str, *, tenant_id: str | None = None) -> WorkflowStep | None:
    """Read the context and business mappings before the standalone session closes."""
    stmt = (
        select(WorkflowStep)
        .filter_by(step_id=step_id)
        .options(selectinload(WorkflowStep.object_mappings), selectinload(WorkflowStep.context))
    )
    if tenant_id:
        stmt = stmt.join(DBContext).where(DBContext.tenant_id == tenant_id)
    step = session.scalars(stmt).first()
    if step is not None:
        restore_initial_response_status(session, step)
    return step


def _workflow_buy_replay_scope(
    session: Session, step: WorkflowStep, *, tenant_id: str, principal_id: str
) -> tuple[str | None, str | None] | None:
    """The canonical account and creation key of a workflow's sole owned buy."""
    buy_ids = {mapping.object_id for mapping in step.object_mappings if mapping.object_type == "media_buy"}
    if len(buy_ids) != 1:
        return None
    stmt = select(MediaBuy.account_id, MediaBuy.idempotency_key).where(
        MediaBuy.tenant_id == tenant_id,
        MediaBuy.principal_id == principal_id,
        MediaBuy.media_buy_id == next(iter(buy_ids)),
    )
    return session.execute(stmt).tuples().one_or_none()


def restore_initial_response_status(session: Session, step: WorkflowStep) -> None:
    """Recover a legacy origin only from its retained, account-scoped original reply.

    Replay expiry does not change the historical response kind. Missing/evicted
    receipts or ambiguous ownership remain unknown, rather than inferring an
    async origin from a workflow status or a principal owner.
    """
    details = step.transaction_details
    if isinstance(details, dict) and _INITIAL_RESPONSE_STATUS in details:
        return
    owner = step.context
    if owner is None or owner.principal_id is None or step.tool_name is None:
        return
    scope = _workflow_buy_replay_scope(session, step, tenant_id=owner.tenant_id, principal_id=owner.principal_id)
    if scope is None:
        return
    account_id, creation_key = scope
    request = step.request_data
    if not isinstance(request, dict):
        return
    key = request.get("idempotency_key") or creation_key
    if account_id is None or not isinstance(key, str):
        return
    scoped = WorkflowRepository(session, owner.tenant_id).get_by_step_id(
        step.step_id, owner.principal_id, account_id=account_id
    )
    if scoped is None:
        return
    cached = IdempotencyAttemptRepository(session, owner.tenant_id).find_including_expired(
        principal_id=owner.principal_id, account_id=account_id, idempotency_key=key
    )
    if cached is None or cached.tool_name != step.tool_name:
        return
    response = cached.response_envelope
    initial = response.get("response")
    if not isinstance(initial, dict):
        return
    if initial.get("task_id") != step.step_id or response.get("status") not in ("submitted", "working"):
        return
    step.transaction_details = _workflow_transaction_details(
        details, None, initial_response=True, response_data=response
    )


def _workflow_transaction_details(
    current: dict[str, Any] | str | None,
    supplied: dict[str, Any] | None,
    *,
    initial_response: bool,
    response_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Preserve the creation-only protocol fact through later vendor audit updates."""
    if supplied is None and not initial_response:
        return None
    details = dict(current) if isinstance(current, dict) else {}
    if isinstance(current, str):
        details["legacy_transaction_details"] = current
    initial_status = details.get(_INITIAL_RESPONSE_STATUS)
    recorded_origin = _INITIAL_RESPONSE_STATUS in details
    if supplied is not None:
        details = dict(supplied)
        details.pop(_INITIAL_RESPONSE_STATUS, None)
        if recorded_origin:
            details[_INITIAL_RESPONSE_STATUS] = initial_status
    if initial_response:
        if response_data is None or not isinstance(response_data.get("status"), str):
            raise ValueError("An initial workflow response must carry its actual protocol status")
        declared_status = response_data["status"]
        if initial_status is not None and initial_status != declared_status:
            raise ValueError("The initial workflow response status is immutable")
        details[_INITIAL_RESPONSE_STATUS] = declared_status
    return details


def record_initial_workflow_response(
    session: Session, step_id: str, response_obj: BaseModel, *, tenant_id: str
) -> None:
    """Capture the initial response kind without regressing current task progress."""
    step = WorkflowRepository(session, tenant_id).get_by_step_id_or_raise(step_id)
    step.transaction_details = _workflow_transaction_details(
        step.transaction_details, None, initial_response=True, response_data=workflow_result_data(response_obj)
    )


def update_workflow_step(
    session: Session,
    step_id: str,
    status: str | None = None,
    response_data: BaseModel | dict[str, Any] | None = None,
    error_message: str | None = None,
    transaction_details: dict[str, Any] | None = None,
    add_comment: dict[str, str] | None = None,
    tenant_id: str | None = None,
    initial_response: bool = False,
) -> WorkflowStep | None:
    """Update and load the values the manager's post-commit notifier consumes."""
    if isinstance(response_data, BaseModel):
        response_data = response_data.model_dump(mode="json")
    step = load_workflow_step(session, step_id, tenant_id=tenant_id)
    if step is None:
        return None
    details = _workflow_transaction_details(
        step.transaction_details, transaction_details, initial_response=initial_response, response_data=response_data
    )
    if details is not None:
        step.transaction_details = details
    if status:
        step.status = status
        if status in ["completed", "failed"] and not step.completed_at:
            step.completed_at = datetime.now(UTC)
    if response_data is not None:
        step.response_data = response_data
    if error_message is not None:
        step.error_message = error_message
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
    resolved_account_id: str | None = None,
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

    # Ownership is captured from the resolved identity when the task is created.
    # It is a role, separate from the business objects that receive notifications.
    mappings = list(object_mappings or ())
    if resolved_account_id is not None:
        scope = {"object_type": "account", "object_id": resolved_account_id, "action": ACCOUNT_SCOPE_ACTION}
        if any(m.get("action") == ACCOUNT_SCOPE_ACTION and m != scope for m in mappings):
            raise ValueError("Conflicting workflow account scope")
        if scope not in mappings:
            mappings.append(scope)

    comments: list[dict[str, Any]] = []
    if initial_comment:
        comments.append({"user": "system", "timestamp": datetime.now(UTC).isoformat(), "text": initial_comment})

    step = WorkflowStep(
        step_id=f"step_{uuid.uuid4().hex[:12]}",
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

    if mappings:
        for mapping in mappings:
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


@overload
def _seller_review(status: str, owner: str, saved_status: str) -> bool: ...


@overload
def _seller_review(
    status: SQLColumnExpression[str], owner: SQLColumnExpression[str], saved_status: SQLColumnExpression[str]
) -> ColumnElement[bool]: ...


def _seller_review[StatusValue: (str, SQLColumnExpression[str])](
    status: StatusValue, owner: StatusValue, saved_status: StatusValue
) -> bool | ColumnElement[bool]:
    """One predicate for actual row values and the SQL filtering/ordering expression.

    An update's saved submitted receipt identifies seller review despite its legacy
    principal owner. A later workflow transition takes precedence over that receipt.
    """
    return (status == "requires_approval") & ((owner != "principal") | (saved_status == "submitted"))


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
    seller_review_label: str | None = None

    def label_for(self, step: WorkflowStep) -> str:
        """Read the same categorical label that the query filters and sorts by."""
        assert self.labels is not None, "A categorical order must declare its labels"
        if self.seller_review_label is not None and _seller_review(
            step.status, step.owner, str((step.response_data or {}).get("status", ""))
        ):
            return self.seller_review_label
        stored = step.status if self.column == "status" else step.tool_name or ""
        return self.labels.get(stored, self.unlabelled)

    def labelled_column(self) -> SQLColumnExpression[str | datetime | None]:
        """The labelled value shared by WHERE and ORDER BY, without a second map."""
        columns: dict[str, SQLColumnExpression[str | datetime | None]] = {
            "created_at": WorkflowStep.created_at,
            "updated_at": func.coalesce(WorkflowStep.completed_at, WorkflowStep.created_at),
            "status": WorkflowStep.status,
            "tool_name": WorkflowStep.tool_name,
        }
        key = columns[self.column]
        if self.labels is not None:
            key = case(dict(self.labels), value=key, else_=self.unlabelled)
        if self.seller_review_label is not None:
            key = case(
                (
                    _seller_review(
                        WorkflowStep.status,
                        WorkflowStep.owner,
                        func.coalesce(WorkflowStep.response_data["status"].as_string(), ""),
                    ),
                    self.seller_review_label,
                ),
                else_=key,
            )
        return key

    def clauses(self) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
        key = self.labelled_column()
        return (key.desc() if self.descending else key.asc()), WorkflowStep.step_id.asc()


# Shared by task reads, labelled SQL filters/order and caller-action writes.
TASK_STATUS_ORDER = StepOrder(
    column="status",
    labels={
        "pending": "submitted",
        "in_progress": "working",
        "requires_approval": "input-required",
        "completed": "completed",
        "failed": "failed",
        "rejected": "rejected",
    },
    unlabelled="unknown",
    seller_review_label="submitted",
)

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

    def get_by_step_id(
        self,
        step_id: str,
        principal_id: str | None = None,
        *,
        account_id: str | None = None,
        caller_action_only: bool = False,
    ) -> WorkflowStep | None:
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
        stmt = self._scoped_steps(principal_id=principal_id, account_id=account_id).where(
            WorkflowStep.step_id == step_id
        )
        if caller_action_only:
            # Terminal caller actions still reach the existing conflict check. An
            # active automation or seller-review task is never buyer-writable.
            stmt = stmt.where(
                WorkflowStep.owner == "principal",
                or_(
                    TASK_STATUS_ORDER.labelled_column() == "input-required",
                    WorkflowStep.status.not_in(INCOMPLETE_TASK_STATUSES),
                ),
            )
        return self._session.scalars(stmt).first()

    def get_by_step_id_or_raise(
        self,
        step_id: str,
        principal_id: str | None = None,
        *,
        account_id: str | None = None,
        caller_action_only: bool = False,
    ) -> WorkflowStep:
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
        step = self.get_by_step_id(
            step_id, principal_id=principal_id, account_id=account_id, caller_action_only=caller_action_only
        )
        if step is None:
            from src.core.exceptions import AdCPTaskNotFoundError

            raise AdCPTaskNotFoundError(details=EntityRefDetails(step_id=step_id))
        return step

    def creation_step_for_buy(self, media_buy_id: str, *, principal_id: str, account_id: str) -> WorkflowStep | None:
        """The original buyer create, never an update, activation or caller-action task.

        Duplicate mappings to the same step do not multiply it. Multiple distinct
        origins are ambiguous and fail rather than completing a guessed task.
        """
        stmt = (
            self._scoped_steps(principal_id=principal_id, account_id=account_id)
            .join(ObjectWorkflowMapping, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
            .where(
                ObjectWorkflowMapping.object_type == "media_buy",
                ObjectWorkflowMapping.object_id == media_buy_id,
                ObjectWorkflowMapping.action == "create",
                WorkflowStep.step_type == "media_buy_creation",
                WorkflowStep.tool_name == "create_media_buy",
            )
        )
        return self._session.scalars(stmt).unique().one_or_none()

    def list_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        status_labels: StepOrder | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
        principal_id: str | None = None,
        account_id: str | None = None,
        order: StepOrder = _NEWEST_FIRST,
    ) -> list[WorkflowStep]:
        """List workflow steps for the tenant, with optional filters.

        Args:
            statuses: Keep steps whose stored status is one of these. An EMPTY collection
                matches nothing, which is the answer to a filter naming only values this
                seller never stores; ``None`` is "not filtered".
            status_labels: When present, statuses name the same labels used for
                response/order rather than raw stored states. Ordinary repository
                callers retain stored-status filtering by omitting it.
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
            status_labels=status_labels,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
            account_id=account_id,
        )
        stmt = stmt.order_by(*order.clauses()).offset(offset).limit(limit)
        return list(self._session.scalars(stmt).all())

    def count_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        status_labels: StepOrder | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        principal_id: str | None = None,
        account_id: str | None = None,
    ) -> int:
        """Count workflow steps matching the given filters.

        Uses the same filter logic as list_by_tenant but returns only the count. The two
        MUST be narrowed together: a count over the tenant beside a page scoped to one
        principal reports how many tasks the OTHER principals have, which is the same
        disclosure by arithmetic. One statement builder serves both, so they cannot drift.
        """
        stmt = self._filtered_steps(
            statuses=statuses,
            status_labels=status_labels,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
            account_id=account_id,
        )
        result = self._session.scalar(select(func.count()).select_from(stmt.subquery()))
        return result or 0

    def _filtered_steps(
        self,
        *,
        statuses: Collection[str] | None,
        status_labels: StepOrder | None,
        tool_names: Collection[str] | None,
        step_ids: Collection[str] | None,
        object_type: str | None,
        object_id: str | None,
        principal_id: str | None,
        account_id: str | None,
    ) -> Select[tuple[WorkflowStep]]:
        """The tenant-scoped step selection both :meth:`list_by_tenant` and :meth:`count_by_tenant` read."""
        stmt = self._scoped_steps(principal_id=principal_id, account_id=account_id)
        if statuses is not None:
            status = WorkflowStep.status if status_labels is None else status_labels.labelled_column()
            stmt = stmt.where(status.in_(list(statuses)))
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

    def _scoped_steps(self, *, principal_id: str | None, account_id: str | None) -> Select[tuple[WorkflowStep]]:
        """One ownership selection for buyer reads, counts and completion.

        Explicit creation-time ownership wins. Historical tasks without that role
        use only authoritative, unambiguous MediaBuy ownership; unknown historical
        creative/generic ownership remains stored, never guessed from a raw request.
        Internal/admin callers omit account_id to retain their trusted tenant view.
        """
        stmt = select(WorkflowStep).join(DBContext).where(DBContext.tenant_id == self._tenant_id)
        if principal_id is not None:
            stmt = stmt.where(DBContext.principal_id == principal_id)
        if account_id is None:
            return stmt

        roles = (
            select(ObjectWorkflowMapping.step_id)
            .where(
                ObjectWorkflowMapping.step_id == WorkflowStep.step_id,
                ObjectWorkflowMapping.action == ACCOUNT_SCOPE_ACTION,
            )
            .correlate(WorkflowStep)
        )
        matches = roles.where(
            ObjectWorkflowMapping.object_type == "account", ObjectWorkflowMapping.object_id == account_id
        ).exists()
        conflicts = roles.where(
            or_(ObjectWorkflowMapping.object_type != "account", ObjectWorkflowMapping.object_id != account_id)
        ).exists()
        # The same already-mapped buy supplies the legacy fallback. A missing,
        # foreign-principal/tenant, null-account or differently-owned buy fails closed.
        buys = (
            select(ObjectWorkflowMapping.step_id)
            .outerjoin(
                MediaBuy,
                and_(
                    ObjectWorkflowMapping.object_id == MediaBuy.media_buy_id,
                    MediaBuy.tenant_id == self._tenant_id,
                    MediaBuy.principal_id == DBContext.principal_id,
                ),
            )
            .where(
                ObjectWorkflowMapping.step_id == WorkflowStep.step_id,
                ObjectWorkflowMapping.object_type == "media_buy",
            )
            .correlate(WorkflowStep, DBContext)
        )
        owned_buy = buys.where(MediaBuy.account_id == account_id).exists()
        bad_buy = buys.where(
            or_(MediaBuy.media_buy_id.is_(None), MediaBuy.account_id.is_(None), MediaBuy.account_id != account_id)
        ).exists()
        return stmt.where(or_(and_(matches, ~conflicts), and_(~roles.exists(), owned_buy, ~bad_buy)))

    # ------------------------------------------------------------------
    # ObjectWorkflowMapping reads
    # ------------------------------------------------------------------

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
        initial_response: bool = False,
    ) -> None:
        """Store a result on the caller's transaction, without emitting a webhook.

        Initial completed/submitted responses are not later task status changes
        (webhooks.mdx, When webhooks fire). Standalone later completions retain
        their existing notification path in ContextManager.
        """
        update_workflow_step(
            self._session,
            step_id,
            status=status,
            response_data=workflow_result_data(response_obj, request_obj),
            initial_response=initial_response,
            error_message=error_message,
            add_comment=add_comment,
            tenant_id=self._tenant_id,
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
