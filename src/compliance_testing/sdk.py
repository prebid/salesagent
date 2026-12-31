"""The ``adcp`` SDK's comply_test_controller dispatcher, reached from this seller's own registry.

The SDK ships the controller: :class:`adcp.server.TestControllerStore` (one method per
scenario; a scenario the store does not override is left out of ``list_scenarios``), the
dispatcher that validates a request against the bundled canonical schema and routes it to
the store, and a sandbox-authority gate. Its public entry points register the tool on the
SDK's own servers (``register_test_controller`` on an SDK MCP server, the SDK's A2A
handler), and this seller serves every tool from :data:`src.core.tools.registry.TOOLS`
instead. The SDK has no public dispatcher yet (adcontextprotocol/adcp-client-python#2195),
so its private ``_handle_test_controller`` and ``_list_scenarios`` are called here and
nowhere else; the ``adcp`` pin is exact, so a change to either arrives with a deliberate
SDK bump.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adcp.server import TestControllerStore
from adcp.server.test_controller import _handle_test_controller, _list_scenarios

from src.compliance_testing.schemas import ComplyTestControllerRequest

if TYPE_CHECKING:
    from adcp.decisioning.context import AuthInfo


def implemented_scenarios(store_type: type[TestControllerStore]) -> tuple[str, ...]:
    """The canonical scenarios *store_type* overrides, in the SDK's order (``list_scenarios`` excluded)."""
    return tuple(_list_scenarios(store_type.__new__(store_type)))


async def dispatch(store: TestControllerStore, req: ComplyTestControllerRequest, *, sandbox: bool) -> dict[str, Any]:
    """Run *req* through the SDK dispatcher against *store*, for a caller this seller has already gated.

    *sandbox* is whether the account the controller's gate resolved is a sandbox account.
    The SDK gate reads it as the resolved account's mode and answers ``FORBIDDEN`` unless it
    is. The resolver handed to the SDK returns that account and never raises or returns
    ``None``, so the SDK's weaker admissions never apply: the wire's ``account.sandbox`` /
    ``context.sandbox`` flags and the ``ADCP_SANDBOX`` environment variable, which it
    consults only when no account resolved, and its ``PERMISSION_DENIED`` refusal (outside
    the ControllerError ``error`` enum in our 9.3.0 pin, fixed upstream in adcontextprotocol/adcp-client-python#2198),
    which it returns only when the resolver raises. This seller's own gate answers
    ``FORBIDDEN`` for those cases before the SDK is reached.

    The SDK dispatches a JSON-shaped request, so the request becomes one here: the scenario,
    its params and the account assertion. ``context`` is not passed: the boundary echoes it.
    """
    account = {"mode": "sandbox" if sandbox else "live"}

    def resolved(ref: dict[str, Any] | None, *, auth_info: AuthInfo | None = None) -> dict[str, str]:
        return account

    payload = req.model_dump(mode="json", exclude_none=True, include={"scenario", "params", "account"})
    return await _handle_test_controller(store, payload, account_resolver=resolved, validate_schema=True)
