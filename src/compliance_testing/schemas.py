"""Request and response models for ``comply_test_controller``, extending the pinned SDK types.

The request is ``compliance/comply-test-controller-request.json``; the response is the
root ``oneOf`` of ``compliance/comply-test-controller-response.json``, of which this slice
returns four branches: ListScenariosSuccess, StateTransitionSuccess, SeedSuccess and
ControllerError. Controller
failures are a RESPONSE branch (``success: false`` plus the controller's own ``error``
enum), not a task-level ``adcp_error`` -- the spec's "Controller-specific enum" note says
storyboards assert on ``path: "error"``, so they are returned, never raised.
"""

from __future__ import annotations

from typing import Any, ClassVar, Self

from adcp.types import AccountReference, AccountReferenceById, AccountReferenceByNaturalKey
from adcp.types import BrandReference as LibraryBrandReference
from adcp.types import ComplyTestControllerRequest as LibraryComplyTestControllerRequest
from adcp.types.domains.compliance.comply_test_controller_request import Account as LibrarySandboxAccount
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse1 as LibraryListScenariosSuccess,
)
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse2 as LibraryStateTransitionSuccess,
)
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse5 as LibrarySeedSuccess,
)
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse8 as LibraryControllerError,
)
from pydantic import ModelWrapValidatorHandler, PrivateAttr, model_validator

from src.core.schemas._base import BuyerRequest, SalesAgentAdcpResponse


class ControllerAccount(LibrarySandboxAccount):
    """The pin's "Sandbox account assertion", with the account reference it carries declared.

    The pinned ``account`` object requires only ``sandbox: true`` and allows other properties,
    and says the seller "MUST refuse the request ... if the targeted account is not a sandbox
    account in the seller's persisted records". The runner targets an account by sending an
    ``AccountReference`` beside the assertion (``account_id``, or ``brand`` + ``operator``),
    so those fields are declared here: an undeclared field is stripped or refused at the
    boundary (CLAUDE.md pattern 7), and the controller could not see which account to check.
    """

    account_id: str | None = None
    brand: LibraryBrandReference | None = None
    operator: str | None = None

    def reference(self) -> AccountReference | None:
        """The account this assertion targets, or None when it names none."""
        if self.account_id:
            return AccountReferenceById(account_id=self.account_id)
        if self.brand is not None and self.operator:
            return AccountReferenceByNaturalKey(brand=self.brand, operator=self.operator, sandbox=True)
        return None


class ComplyTestControllerRequest(BuyerRequest, LibraryComplyTestControllerRequest):
    """The pinned controller request, with ``account`` narrowed to :class:`ControllerAccount`.

    The boundary does NOT resolve the account (:meth:`get_account` answers None). The
    controller resolves it itself, through the resolver's lookup
    (:func:`src.core.resolved_identity.with_account`), because a refusal must reach the
    caller as the ControllerError branch with ``FORBIDDEN``: ``comply-controller-mode-gate.yaml``
    sends a live-mode principal with an account it holds no sandbox grant for, and grades
    ``error: FORBIDDEN`` on the response, which a boundary refusal (a task-level
    ``ACCOUNT_NOT_FOUND``) does not satisfy.
    """

    TAGS: ClassVar[tuple[str, ...]] = ("compliance", "testing", "sandbox")

    account: ControllerAccount | None = None

    # The SDK fills defaults even with exclude_unset (create_media_buy normalizes
    # status in a before-validator). Keep the submitted result for storage after
    # both SDK dispatch and validation against the originating task's branch.
    _submitted_result: dict[str, Any] | None = PrivateAttr(default=None)

    @model_validator(mode="wrap")
    @classmethod
    def keep_submitted_result(cls, value: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        params = value.get("params") if isinstance(value, dict) else None
        result = params.get("result") if isinstance(params, dict) else None
        request = handler(value)
        if request.scenario == "force_task_completion" and isinstance(result, dict):
            request._submitted_result = result.copy()
        return request

    def get_account(self) -> None:
        return None


class ComplyTestControllerResult(SalesAgentAdcpResponse):
    """The controller's response branches, as one nameable type."""


class ComplyListScenariosSuccess(LibraryListScenariosSuccess, ComplyTestControllerResult):
    """``list_scenarios``: the scenarios this seller implements."""


class ComplySeedSuccess(LibrarySeedSuccess, ComplyTestControllerResult):
    """A ``seed_*`` scenario created the fixture, or found an equivalent one already there."""


class ComplyStateTransitionSuccess(LibraryStateTransitionSuccess, ComplyTestControllerResult):
    """A ``force_*`` scenario moved an entity from ``previous_state`` to ``current_state``."""


class ComplyControllerError(LibraryControllerError, ComplyTestControllerResult):
    """A scenario that failed, with the controller's own error code."""
