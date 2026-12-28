"""``comply_test_controller``: dispatch one scenario, after the per-request sandbox gates.

Spec: AdCP ``docs/building/by-layer/L3/comply-test-controller.mdx`` at the pinned version
(scenarios, "Seeding semantics and ordering", "Error codes", "Capability discovery").
Graded by every storyboard that declares ``requires: [controller]`` -- the runner's
``__controller_seeding__`` phase calls ``list_scenarios`` and then one ``seed_*`` per
fixture entry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from src.compliance_testing.schemas import (
    ComplyControllerError,
    ComplyListScenariosSuccess,
    ComplySeedSuccess,
    ComplyTestControllerRequest,
    ComplyTestControllerResult,
)
from src.compliance_testing.seeding import (
    ControllerFailure,
    SeedOutcome,
    caller_has_sandbox_account,
    seed_account,
    seed_pricing_option,
    seed_product,
)
from src.core.resolved_identity import ResolvedIdentity

logger = logging.getLogger(__name__)

#: The adapter whose state this controller may write. Seeding a tenant that fronts a real
#: ad server would put fixtures beside live inventory, which the spec's "Translator and
#: adapter sellers that front platforms which cannot seed state" carve-out exists to avoid.
_SEEDABLE_ADAPTER = "mock"


def _require(params: Any, *names: str) -> list[str]:
    values = [getattr(params, name, None) if params is not None else None for name in names]
    missing = [name for name, value in zip(names, values, strict=True) if not value]
    if missing:
        raise ControllerFailure("INVALID_PARAMS", f"params.{' and params.'.join(missing)} required")
    return [str(value) for value in values]


def _fixture(params: Any) -> dict[str, Any]:
    return dict(params.fixture or {}) if params is not None else {}


def _seed_account(req: ComplyTestControllerRequest, identity: ResolvedIdentity) -> SeedOutcome:
    (account_id,) = _require(req.params, "account_id")
    return seed_account(identity, account_id, _fixture(req.params))


def _seed_product(req: ComplyTestControllerRequest, identity: ResolvedIdentity) -> SeedOutcome:
    (product_id,) = _require(req.params, "product_id")
    return seed_product(identity, product_id, _fixture(req.params))


def _seed_pricing_option(req: ComplyTestControllerRequest, identity: ResolvedIdentity) -> SeedOutcome:
    product_id, pricing_option_id = _require(req.params, "product_id", "pricing_option_id")
    return seed_pricing_option(identity, product_id, pricing_option_id, _fixture(req.params))


_SEEDS: dict[str, Callable[[ComplyTestControllerRequest, ResolvedIdentity], SeedOutcome]] = {
    "seed_account": _seed_account,
    "seed_product": _seed_product,
    "seed_pricing_option": _seed_pricing_option,
}

#: Every canonical scenario this controller implements, ``list_scenarios`` excluded (the
#: capability block's own rule: "excluding list_scenarios because that value is a discovery
#: operation rather than a test capability").
SCENARIOS: tuple[str, ...] = tuple(_SEEDS)


def _refuse_unseedable_tenant(identity: ResolvedIdentity) -> None:
    tenant = identity.tenant
    if tenant.ad_server != _SEEDABLE_ADAPTER:
        raise ControllerFailure(
            "FORBIDDEN", f"this tenant's adapter is {tenant.ad_server!r}; the controller seeds only the mock adapter"
        )
    if not tenant.account_sandbox:
        raise ControllerFailure("FORBIDDEN", "this tenant does not declare sandbox accounts (account.sandbox)")
    if not caller_has_sandbox_account(identity):
        raise ControllerFailure(
            "FORBIDDEN", "comply_test_controller requires a sandbox account; the caller holds only live accounts"
        )


def _comply_test_controller_impl(
    req: ComplyTestControllerRequest, identity: ResolvedIdentity
) -> ComplyTestControllerResult:
    """Run one controller scenario for the authenticated caller.

    The gates run BEFORE scenario dispatch, so a live caller gets ``FORBIDDEN`` for every
    scenario name, known or not (comply-controller-mode-gate.yaml: "return FORBIDDEN before
    dispatching any scenario"; UNKNOWN_SCENARIO and NOT_FOUND are non-conformant there).
    """
    try:
        _refuse_unseedable_tenant(identity)
        if req.scenario == "list_scenarios":
            return ComplyListScenariosSuccess(success=True, scenarios=list(SCENARIOS))
        seed = _SEEDS.get(req.scenario)
        if seed is None:
            # Open-for-extension enum: an unknown scenario is a coverage gap, never a schema error.
            raise ControllerFailure("UNKNOWN_SCENARIO", f"scenario {req.scenario!r} is not implemented")
        outcome = seed(req, identity)
    except ControllerFailure as failure:
        return ComplyControllerError(success=False, error=failure.code, error_detail=failure.detail)
    except Exception as exc:  # noqa: BLE001 - the spec's INTERNAL_ERROR, with the cause, on a sandbox-only tool
        logger.exception("comply_test_controller %s failed", req.scenario)
        return ComplyControllerError(
            success=False, error="INTERNAL_ERROR", error_detail=f"{type(exc).__name__}: {exc}"[:500]
        )
    return ComplySeedSuccess(success=True, message=outcome.message)
