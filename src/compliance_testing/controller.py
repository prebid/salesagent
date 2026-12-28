"""``comply_test_controller``: this seller's sandbox gate in front of the SDK's controller.

Spec: AdCP ``docs/building/by-layer/L3/comply-test-controller.mdx`` at the pinned version
(scenarios, "Seeding semantics and ordering", "Error codes", "Capability discovery").
Graded by every storyboard that declares ``requires: [controller]`` -- the runner's
``__controller_seeding__`` phase calls ``list_scenarios`` and then one ``seed_*`` per
fixture entry.

The ``adcp`` SDK owns the controller protocol: request validation, scenario dispatch,
``list_scenarios`` and the error shape (:mod:`src.compliance_testing.sdk`). This module owns
what only this seller can decide: which account a request targets and whether it is a
sandbox account the caller holds (:func:`_sandbox_gate`). The scenarios themselves are
:class:`src.compliance_testing.store.SalesAgentControllerStore`.
"""

from __future__ import annotations

import logging

from adcp.server import TestControllerError
from pydantic import TypeAdapter

from src.compliance_testing.accounts import caller_holds_a_sandbox_account
from src.compliance_testing.schemas import (
    ComplyControllerError,
    ComplyForcedDirectiveSuccess,
    ComplyListScenariosSuccess,
    ComplySeedSuccess,
    ComplyStateTransitionSuccess,
    ComplyTestControllerRequest,
    ComplyTestControllerResult,
)
from src.compliance_testing.sdk import dispatch, implemented_scenarios
from src.compliance_testing.store import SalesAgentControllerStore
from src.core.exceptions import AdCPSalesAgentError
from src.core.resolved_identity import AccountIdentity, ResolvedIdentity, with_account

logger = logging.getLogger(__name__)

#: The adapter whose state this controller may write. Seeding a tenant that fronts a real
#: ad server would put fixtures beside live inventory, which the spec's "Translator and
#: adapter sellers that front platforms which cannot seed state" carve-out exists to avoid.
_SEEDABLE_ADAPTER = "mock"


#: Every canonical scenario this controller implements, ``list_scenarios`` excluded (the
#: capability block's own rule: "excluding list_scenarios because that value is a discovery
#: operation rather than a test capability"): the methods the store overrides, which is
#: also what the SDK dispatcher answers ``list_scenarios`` with.
SCENARIOS: tuple[str, ...] = implemented_scenarios(SalesAgentControllerStore)

#: The response branches this controller returns, read off the SDK dispatcher's result.
_RESULT: TypeAdapter[ComplyTestControllerResult] = TypeAdapter(
    ComplyListScenariosSuccess
    | ComplyStateTransitionSuccess
    | ComplyForcedDirectiveSuccess
    | ComplySeedSuccess
    | ComplyControllerError
)


def _sandbox_gate(req: ComplyTestControllerRequest, identity: ResolvedIdentity) -> AccountIdentity | None:
    """The caller with the sandbox account the request targets, None when it targets none, or ``FORBIDDEN``.

    THE GATE every scenario runs behind, before it reads or writes anything of its own.
    comply-test-controller.mdx, Sandbox gating: "Sandbox gating is enforced per-request on the
    account reference", and the request's ``account`` schema: the seller "MUST refuse the
    request ... if the targeted account is not a sandbox account in the seller's persisted
    records".

    An account the request names is resolved through the resolver's own lookup, scoped to
    this principal's grants, so an account it does not hold is refused like a live one.
    The bare ``{sandbox: true}`` assertion names none (the runner sends it on its negative
    controller probes); then the caller must hold a sandbox account, which a live-mode
    principal does not ("The denial here comes from the seller resolving the auth principal
    to a live-mode account", comply-controller-mode-gate.yaml), and the request may not write:
    every seed needs the account it targets.
    """
    tenant = identity.tenant
    if tenant.ad_server != _SEEDABLE_ADAPTER:
        raise TestControllerError(
            "FORBIDDEN", f"this tenant's adapter is {tenant.ad_server!r}; the controller seeds only the mock adapter"
        )
    if not tenant.account_sandbox:
        raise TestControllerError("FORBIDDEN", "this tenant does not declare sandbox accounts (account.sandbox)")
    reference = req.account.reference() if req.account is not None else None
    if reference is None:
        if not caller_holds_a_sandbox_account(identity):
            raise TestControllerError(
                "FORBIDDEN", "comply_test_controller requires a sandbox account; the caller holds only live accounts"
            )
        return None
    try:
        scoped = with_account(identity, reference)
    except AdCPSalesAgentError as exc:
        raise TestControllerError(
            "FORBIDDEN", f"the targeted account is not a sandbox account this caller holds ({exc.error_code})"
        ) from exc
    if not scoped.in_sandbox:
        raise TestControllerError(
            "FORBIDDEN", "comply_test_controller requires a sandbox account; this account is live"
        )
    return scoped


def _seed_scope(req: ComplyTestControllerRequest) -> str | None:
    """The storyboard this request belongs to: its ``context.correlation_id`` up to the last ``--``."""
    context = req.get_context()
    correlation = (context.model_extra or {}).get("correlation_id") if context is not None else None
    return correlation.rsplit("--", 1)[0] if isinstance(correlation, str) and correlation else None


async def _comply_test_controller_impl(
    req: ComplyTestControllerRequest, identity: ResolvedIdentity
) -> ComplyTestControllerResult:
    """Run one controller scenario for the authenticated caller.

    The gate runs BEFORE the SDK dispatcher, for every scenario name including
    ``list_scenarios``, so a live caller gets ``FORBIDDEN`` whatever it asks
    (comply-controller-mode-gate.yaml: "return FORBIDDEN before dispatching any scenario";
    UNKNOWN_SCENARIO and NOT_FOUND are non-conformant there). The SDK's own gate exempts
    ``list_scenarios`` and refuses an unresolvable account with ``PERMISSION_DENIED``
    (adcontextprotocol/adcp-client-python#2196), so this gate is the one that answers
    ``FORBIDDEN``; the SDK gate then checks the resolved account's mode a second time
    (:func:`src.compliance_testing.sdk.dispatch`).
    """
    try:
        scoped = _sandbox_gate(req, identity)
    except TestControllerError as refusal:
        return ComplyControllerError(success=False, error=refusal.code, error_detail=str(refusal))
    store = SalesAgentControllerStore(scoped, _seed_scope(req), caller=identity)
    # A bare assertion reaches here only when the caller holds a sandbox account.
    result = await dispatch(store, req, sandbox=scoped is None or scoped.in_sandbox)
    if result.get("error") == "INTERNAL_ERROR":
        logger.error("comply_test_controller %s failed: %s", req.scenario, result.get("error_detail"))
    return _RESULT.validate_python(result)
