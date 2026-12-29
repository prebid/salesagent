"""Slice 3b: ``force_get_products_arm`` and ``force_upstream_unavailable``.

Both register a directive the targeted sandbox account's next ``get_products`` call obeys,
in :data:`src.compliance_testing.sandbox_directives.SANDBOX_DIRECTIVES`; that module documents why a
directive cannot reach a live account. Spec: AdCP ``comply-test-controller.mdx`` at the
pinned version; graded by ``get_products_async.yaml``, ``get_products_rejected.yaml`` and
``stale-response-advisory.yaml``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adcp.server import TestControllerError

from src.compliance_testing.sandbox_directives import (
    DEFAULT_CACHE_AGE_SECONDS,
    GET_PRODUCTS,
    SANDBOX_DIRECTIVES,
    RejectedArm,
    SubmittedArm,
    UpstreamOutage,
)
from src.compliance_testing.scenarios._base import ScenarioBase, required

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class DirectiveScenarios(ScenarioBase):
    async def force_get_products_arm(
        self,
        arm: str,
        task_id: str | None = None,
        message: str | None = None,
        reason: str | None = None,
        suggestions: list[str] | None = None,
        *,
        account: dict[str, Any] | None = None,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """Shape the targeted account's next brief-mode get_products into *arm*.

        The SDK dispatcher has already checked the arm's parameters (``submitted`` needs
        ``task_id`` and refuses ``reason``/``suggestions``; ``rejected`` needs ``reason``).
        *account* is the wire assertion the gate already resolved, so it is not read here.
        """
        identity = self._writable("force_get_products_arm")
        if arm == "submitted":
            claimed = required(task_id, "task_id")
            SANDBOX_DIRECTIVES.force_get_products_arm(identity, SubmittedArm(task_id=claimed, message=message))
            forced: dict[str, Any] = {"arm": "submitted", "task_id": claimed}
        else:
            stated = required(reason, "reason")
            SANDBOX_DIRECTIVES.force_get_products_arm(
                identity, RejectedArm(reason=stated, suggestions=tuple(suggestions) if suggestions else None)
            )
            forced = {"arm": "rejected", "reason": stated, **({"suggestions": suggestions} if suggestions else {})}
        return {"forced": forced, "message": f"next brief-mode get_products returns the {arm} arm"}

    async def force_upstream_unavailable(
        self,
        tool: str,
        upstream_name: str | None = None,
        cache_age_seconds: int | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """Mark *tool*'s upstream unavailable for the targeted account's next call to it.

        Only ``get_products`` has a stale-cache answer here; another tool is ``INVALID_PARAMS``.
        The scenario's spec signature has no ``account`` parameter, and
        ``stale-response-advisory.yaml`` sends a bare ``{sandbox: true}`` assertion. So a bare
        assertion the gate admitted registers the outage for the caller's principal instead
        of one account (:meth:`ScenarioBase._bare_sandbox_caller`); it is still applied only
        to that principal's sandbox accounts.
        """
        if tool != GET_PRODUCTS:
            raise TestControllerError(
                "INVALID_PARAMS", f"this seller forces an upstream outage for {GET_PRODUCTS} only, not {tool!r}"
            )
        age = DEFAULT_CACHE_AGE_SECONDS if cache_age_seconds is None else cache_age_seconds
        if age < 0:
            raise TestControllerError("INVALID_PARAMS", "params.cache_age_seconds must be at least 0")
        outage = UpstreamOutage(upstream_name=upstream_name, cache_age_seconds=age)
        if self._account is None:
            SANDBOX_DIRECTIVES.force_upstream_unavailable_for_caller(
                self._bare_sandbox_caller("force_upstream_unavailable"), tool, outage
            )
        else:
            SANDBOX_DIRECTIVES.force_upstream_unavailable(self._writable("force_upstream_unavailable"), tool, outage)
        upstream = f" {upstream_name!r}" if upstream_name else ""
        return {"message": f"{tool}'s upstream{upstream} is unavailable for the next call"}
