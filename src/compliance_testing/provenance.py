"""Record the test agent's observations for explicit, controller-owned sandbox assignments."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from adcp.server import TestControllerError
from adcp.types.domains.creative.get_creative_features_terminal_success import GetCreativeFeaturesSuccess
from pydantic import ValidationError

from src.compliance_testing.scenarios._base import ScenarioBase, required
from src.compliance_testing.seeding import _CONFORMANCE_VERIFIER
from src.core.database.models import Product
from src.core.database.repositories.sandbox_audit import observation_records, verification_input
from src.core.database.repositories.uow import CreativeUoW
from src.core.exceptions import AdCPServiceUnavailableError
from src.core.helpers.adapter_helpers import request_signer_for_tenant
from src.core.helpers.mcp_tool_payload import extract_tool_payload
from src.core.idempotency_canonical import canonical_payload_hash
from src.core.resolved_identity import ResolvedIdentity
from src.core.utils.mcp_client import call_mcp_tool
from src.core.validation_helpers import run_async_in_sync_context

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


def _approved(product: Product, manifest: dict[str, Any]) -> bool:
    """Only a manifest-wide nomination of the seeded test service. No mixed or overridden claims."""
    for slot in manifest["assets"].values():
        if any(item.get("provenance") for item in (slot if isinstance(slot, list) else [slot])):
            return False
    accepted = [
        entry
        for entry in (product.creative_policy or {}).get("accepted_verifiers", [])
        if entry.get("agent_url") == _CONFORMANCE_VERIFIER and entry.get("feature_id", "ai_generated") == "ai_generated"
    ]
    claim = manifest["provenance"]
    nominated = False
    for layer in [*claim.get("embedded_provenance", []), *claim.get("watermarks", [])]:
        pointer = layer.get("verify_agent")
        if not pointer:
            continue
        if pointer.get("agent_url") != _CONFORMANCE_VERIFIER:
            return False
        if not any(
            not entry.get("providers")
            or layer["provider"].casefold() in {name.casefold() for name in entry["providers"]}
            for entry in accepted
        ):
            return False
        nominated = True
    return nominated


_VERIFIER_TIMEOUT_SECONDS = 10


async def _observe(tenant_id: str, arguments: dict[str, Any]) -> list[dict]:
    """One call to the fixed non-billable test service. The response is the only evidence."""
    try:
        async with asyncio.timeout(_VERIFIER_TIMEOUT_SECONDS):
            result = await call_mcp_tool(
                agent_url=_CONFORMANCE_VERIFIER,
                tool="get_creative_features",
                arguments=arguments,
                max_attempts=1,
                timeout=_VERIFIER_TIMEOUT_SECONDS,
                # Keep the synchronous signing read off the transaction thread, including during sync_creatives.
                sign=await asyncio.to_thread(request_signer_for_tenant, tenant_id=tenant_id),
            )
    except TimeoutError as exc:
        raise AdCPServiceUnavailableError() from exc
    if result.is_error:
        raise AdCPServiceUnavailableError()
    try:
        response = GetCreativeFeaturesSuccess.model_validate(extract_tool_payload(result))
    except ValidationError:
        raise AdCPServiceUnavailableError() from None
    if not any(
        feature.feature_id == "ai_generated" and isinstance(feature.value, bool) for feature in response.results
    ):
        raise AdCPServiceUnavailableError()
    return observation_records(response)


def observe_assignments(
    identity: ResolvedIdentity, uow: CreativeUoW, assignments: Sequence[Any], synced: Sequence[Any]
) -> None:
    """Observe an assigned creative supplied in this call, in the transaction that accepted it."""
    if (
        not identity.in_sandbox
        or identity.account is None
        or identity.tenant.ad_server != "mock"
        or not identity.tenant.account_sandbox
    ):
        return
    assert uow.creatives and uow.assignments and uow.media_buys
    if uow.creatives.is_preview:
        return
    principal = identity.principal_id
    if not principal:
        return
    account_id = identity.account.account_id
    submitted = {item.creative_id for item in synced}
    for assignment in assignments:
        cid = assignment.creative_id
        if cid not in submitted:
            continue
        buy = uow.media_buys.get_by_id(assignment.media_buy_id)
        if not buy or (buy.principal_id, buy.account_id) != (principal, account_id):
            continue
        package = uow.media_buys.get_package(assignment.media_buy_id, assignment.package_id)
        product_id = (package.package_config or {}).get("product_id") if package else None
        product = uow.assignments.get_product_by_id(product_id) if product_id else None
        if not product or (product.seed_principal_id, product.seed_account_id) != (principal, account_id):
            continue
        row = uow.creatives.accepted_sandbox_creative(cid, principal)
        arguments = verification_input(row) if row else None
        if not row or not arguments or not _approved(product, arguments["creative_manifest"]):
            continue
        revision = canonical_payload_hash(arguments)
        arguments["idempotency_key"] = canonical_payload_hash(
            {
                "tenant": identity.tenant_id,
                "account": account_id,
                "principal": principal,
                "creative": cid,
                "revision": revision,
            }
        )

        def observe(payload: dict[str, Any] = arguments) -> list[dict]:
            return run_async_in_sync_context(_observe(identity.tenant_id, payload))

        observations = uow.creatives.outbound(observe)
        if observations is not None:
            uow.creatives.record_sandbox_audit(row, account_id, product, revision, observations)
        submitted.discard(cid)


class ProvenanceScenarios(ScenarioBase):
    async def query_provenance_audit_observations(
        self, creative_id: str, *, context: ToolContext | None = None
    ) -> dict[str, Any]:
        identity = self._writable("query_provenance_audit_observations")
        cid = required(creative_id, "creative_id")
        with CreativeUoW(identity.tenant_id) as uow:
            assert uow.creatives is not None
            audit = uow.creatives.sandbox_audit(identity.principal_id, identity.account.account_id, cid)
            row = uow.creatives.get_by_id(cid, identity.principal_id) if audit else None
            request = verification_input(row) if row else None
            if not audit or not request or canonical_payload_hash(request) != audit.revision:
                raise TestControllerError("NOT_FOUND", "No sandbox verification for this creative revision")
            return {"creative_id": cid, "audit_observations": audit.observations}
