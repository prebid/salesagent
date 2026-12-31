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

from typing import Annotated, Any, ClassVar

from adcp.types import AccountReference, AccountReferenceById, AccountReferenceByNaturalKey
from adcp.types import BrandReference as LibraryBrandReference
from adcp.types import ComplyTestControllerRequest as LibraryComplyTestControllerRequest
from adcp.types.base import NoExplicitNull
from adcp.types.domains.compliance.comply_test_controller_request import Account as LibrarySandboxAccount
from adcp.types.domains.compliance.comply_test_controller_request import Params as LibraryParams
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
from pydantic import AfterValidator, WithJsonSchema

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


def _result_object(value: Any) -> dict[str, Any] | None:
    if value is not None and not isinstance(value, dict):
        raise ValueError("result must be an object")
    return value


class Params(LibraryParams):
    """Only the originating task can select the result schema. Preserve the submitted document.

    ``result`` is annotated ``Any`` so it can replace the library's completion union; the validator
    keeps it a JSON object and the schema advertises one.
    """

    result: Annotated[
        Any,
        NoExplicitNull,
        AfterValidator(_result_object),
        WithJsonSchema({"additionalProperties": True, "type": "object"}),
    ] = None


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

    params: Annotated[Params | None, NoExplicitNull] = None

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
