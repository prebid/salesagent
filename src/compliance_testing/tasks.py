"""``force_task_completion``: resolve a caller's submitted task to ``completed`` with a given result.

Spec: comply-test-controller.mdx at the pinned version, § ``force_task_completion``. The
task is a workflow step, the row ``get_task_status`` and ``list_tasks`` read
(:mod:`src.core.tools.task_management`). It is found through the same principal-scoped
lookup those reads use, and completed through
:meth:`src.core.context_manager.ContextManager.update_workflow_step`, the production write
that also sends the push notification the task's request registered.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from adcp.server import TestControllerError
from adcp.types import AccountReference
from adcp.types.domains.compliance.get_creative_features_completion import GetCreativeFeaturesComplianceCompletion
from adcp.types.domains.media_buy.create_media_buy_response import CreateMediaBuyResponse1
from adcp.types.domains.media_buy.get_products_response import GetProductsResponse as LibraryGetProductsResponse
from adcp.types.domains.signals.get_signals_response import GetSignalsResponse as LibraryGetSignalsResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from src.core.context_manager import get_context_manager
from src.core.database.repositories.uow import WorkflowUoW
from src.core.exceptions import AdCPSalesAgentError, AdCPValidationError
from src.core.resolved_identity import AccountIdentity, with_account
from src.core.tools.task_management import _spec_task_status, _spec_task_type

#: compliance/task-completion-data.json: the completion branch for each task type the
#: scenario supports. A result for a task of another type has no branch to match. The
#: pinned wire shapes, not this seller's response models: the result is the caller's
#: document (it carries ``context``, which a response model refuses), and only its
#: acceptance is decided here.
_COMPLETION_BRANCH: dict[str, type[BaseModel]] = {
    "get_products": LibraryGetProductsResponse,
    "get_signals": LibraryGetSignalsResponse,
    "create_media_buy": CreateMediaBuyResponse1,
    "get_creative_features": GetCreativeFeaturesComplianceCompletion,
}

_ACCOUNT_REFERENCE: TypeAdapter[AccountReference] = TypeAdapter(AccountReference)

#: "Source state MUST be submitted, working, or input-required".
_OPEN_STATES = frozenset({"submitted", "working", "input-required"})


@dataclass(frozen=True)
class TaskTransition:
    """The StateTransitionSuccess body for one completion."""

    task_id: str
    previous_state: str
    current_state: str = "completed"

    def body(self) -> dict[str, Any]:
        return {
            "previous_state": self.previous_state,
            "current_state": self.current_state,
            "message": f"Task {self.task_id} transitioned from {self.previous_state} to {self.current_state}",
        }


def _validated_result(task_type: str, result: dict[str, Any]) -> None:
    """Refuse *result* with ``INVALID_PARAMS`` unless it matches *task_type*'s completion branch."""
    branch = _COMPLETION_BRANCH.get(task_type)
    if branch is None:
        raise TestControllerError(
            "INVALID_PARAMS",
            f"force_task_completion completes {', '.join(sorted(_COMPLETION_BRANCH))} tasks; this task is {task_type}",
        )
    try:
        branch.model_validate(result)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"]) or "result"
        raise TestControllerError(
            "INVALID_PARAMS", f"result does not match the {task_type} completion: {where}: {error['msg']}"
        ) from exc


def _requested_for(identity: AccountIdentity, request: dict[str, Any] | None) -> bool:
    """Whether the request that opened a task named *identity*'s account.

    The workflow step records the principal, not the account, so the account comes from the
    stored request's ``account`` reference, resolved through the same lookup the controller's
    gate uses. A request that names no account, or one this principal cannot resolve, owns
    no account the controller can act for.
    """
    reference = (request or {}).get("account")
    if not isinstance(reference, dict):
        return False
    try:
        owner = with_account(identity, _ACCOUNT_REFERENCE.validate_python(reference))
    except (ValidationError, AdCPSalesAgentError):
        return False
    return owner.account.account_id == identity.account.account_id


def complete_task(identity: AccountIdentity, task_id: str, result: dict[str, Any]) -> TaskTransition:
    """Complete the caller's task *task_id* with *result*, or raise the controller error the spec names.

    ``NOT_FOUND`` when the caller's principal owns no such task (the answer ``get_task_status``
    gives for another principal's task) or the task was opened for another account. An
    identical replay of a completion is a no-op that reports ``completed`` to ``completed``;
    a terminal task otherwise refuses with ``INVALID_TRANSITION``. The result is stored as
    the caller sent it: validation only decides whether it is accepted.
    """
    tenant_id = identity.tenant_id
    with WorkflowUoW(tenant_id) as uow:
        assert uow.workflows is not None
        step = uow.workflows.get_by_step_id(task_id, principal_id=identity.principal.principal_id)
        if step is None:
            raise TestControllerError("NOT_FOUND", f"no task {task_id} for this account")
        request = step.request_data
        state = _spec_task_status(step)
        stored = step.response_data
        try:
            task_type: str | None = _spec_task_type(step)
        except AdCPValidationError:
            task_type = None

    # Forced discovery can run against an already resolved account without the
    # brief repeating it. Only the get_products directive writes this ownership
    # metadata. Never fall back to a conflicting buyer-supplied account.
    forced_owner = (request or {}).get("sandbox_account_id") if task_type == "get_products" else None
    owns_task = (
        forced_owner == identity.account.account_id if forced_owner is not None else _requested_for(identity, request)
    )
    if not owns_task:
        raise TestControllerError("NOT_FOUND", f"no task {task_id} for this account")
    if task_type is None:
        raise TestControllerError(
            "INVALID_PARAMS", f"task {task_id} is not an AdCP task force_task_completion can complete"
        )
    if state == "completed" and stored == result:
        return TaskTransition(task_id, previous_state="completed")
    if state not in _OPEN_STATES:
        raise TestControllerError(
            "INVALID_TRANSITION", f"task {task_id} is {state}; only an open task can be completed", current_state=state
        )
    _validated_result(task_type, result)
    get_context_manager().update_workflow_step(task_id, status="completed", response_data=result, tenant_id=tenant_id)
    return TaskTransition(task_id, previous_state=state)
