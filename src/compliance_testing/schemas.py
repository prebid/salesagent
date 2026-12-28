"""Request and response models for ``comply_test_controller``, extending the pinned SDK types.

The request is ``compliance/comply-test-controller-request.json``; the response is the
root ``oneOf`` of ``compliance/comply-test-controller-response.json``, of which this slice
returns three branches: ListScenariosSuccess, SeedSuccess and ControllerError. Controller
failures are a RESPONSE branch (``success: false`` plus the controller's own ``error``
enum), not a task-level ``adcp_error`` -- the spec's "Controller-specific enum" note says
storyboards assert on ``path: "error"``, so they are returned, never raised.
"""

from __future__ import annotations

from typing import ClassVar

from adcp.types import ComplyTestControllerRequest as LibraryComplyTestControllerRequest
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse1 as LibraryListScenariosSuccess,
)
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse5 as LibrarySeedSuccess,
)
from adcp.types.domains.compliance.comply_test_controller_response import (
    ComplyTestControllerResponse8 as LibraryControllerError,
)

from src.core.schemas._base import BuyerRequest, SalesAgentAdcpResponse


class ComplyTestControllerRequest(BuyerRequest, LibraryComplyTestControllerRequest):
    """The pinned controller request, unchanged.

    ``account`` here is the schema's "Sandbox account assertion" (``{sandbox: true}``), not
    an ``AccountReference``: it names no account the resolver could look up, so the boundary
    must not try. The controller verifies sandbox status itself, against persisted rows, on
    the accounts ``params`` names (Sandbox gating: "enforced per-request on the account
    reference").
    """

    TAGS: ClassVar[tuple[str, ...]] = ("compliance", "testing", "sandbox")

    def get_account(self) -> None:
        return None


class ComplyTestControllerResult(SalesAgentAdcpResponse):
    """The controller's response branches, as one nameable type."""


class ComplyListScenariosSuccess(LibraryListScenariosSuccess, ComplyTestControllerResult):
    """``list_scenarios``: the scenarios this seller implements."""


class ComplySeedSuccess(LibrarySeedSuccess, ComplyTestControllerResult):
    """A ``seed_*`` scenario created the fixture, or found an equivalent one already there."""


class ComplyControllerError(LibraryControllerError, ComplyTestControllerResult):
    """A scenario that failed, with the controller's own error code."""
