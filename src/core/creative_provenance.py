"""Seller provenance checks for uploads and later package assignments (AdCP 3.2.7)."""

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from adcp.types.domains.core.creative_policy import AcceptedVerifier, ProvenanceRequirements
from adcp.types.domains.core.provenance import EmbeddedProvenanceItem, Provenance, Watermark
from adcp.types.domains.creative.audit_observation import CreativeAuditObservation
from adcp.types.legacy import LegacyCreativeAsset

from src.core.database.mapping.creative import audit_records
from src.core.errors.details import EntityRefDetails, ProvenanceContradictionDetails
from src.core.exceptions import (
    AdCPConfigurationError,
    AdCPProvenanceClaimContradictedError,
    AdCPProvenanceDigitalSourceTypeMissingError,
    AdCPProvenanceDisclosureMissingError,
    AdCPProvenanceEmbeddedMissingError,
    AdCPProvenanceRequiredError,
    AdCPProvenanceSyntheticDepictionMissingError,
    AdCPProvenanceVerifierNotAcceptedError,
    AdCPSalesAgentError,
    AdCPServiceUnavailableError,
)
from src.core.idempotency_canonical import canonical_payload_hash
from src.core.schemas import CreativeFormatIdentity, canonical_agent_url
from src.core.validation_helpers import run_async_in_sync_context

if TYPE_CHECKING:
    from src.core.database.repositories.creative import CreativeRepository

logger = logging.getLogger(__name__)


def _claims(manifest: dict[str, Any]) -> Iterator[tuple[str, Provenance, dict[str, Any]]]:
    """core/provenance.json: a slot declaration replaces inherited provenance in full."""
    inherited: dict[str, Any] = {}
    overrides = []
    for key, slot in manifest["assets"].items():
        assets = getattr(slot, "root", slot)
        multiple = isinstance(assets, list)
        for i, asset in enumerate(assets if multiple else [assets]):
            item = getattr(asset, "root", asset)
            claim = item.get("provenance") if isinstance(item, dict) else getattr(item, "provenance", None)
            if claim is not None:
                path = f"assets.{key}" + (f"[{i}]" if multiple else "")
                # The SDK generates a separate Provenance class for inline assets.
                resolved = Provenance.model_validate(claim, from_attributes=True)
                # A detection on a different item in the same array cannot refute this claim.
                target = {**manifest, "assets": {key: [item] if multiple else item}, "provenance": resolved}
                overrides.append((f"{path}.provenance", resolved, target))
            elif multiple:
                inherited.setdefault(key, []).append(item)
            else:
                inherited[key] = item
    # Never send an overriding asset as evidence about its parent's claim.
    if manifest.get("provenance") is not None and (inherited or not overrides):
        yield "provenance", Provenance.model_validate(manifest["provenance"]), {**manifest, "assets": inherited}
    yield from overrides


def _require_fields(path: str, claim: Provenance, rules: ProvenanceRequirements, details: EntityRefDetails) -> None:
    if rules.require_digital_source_type and claim.digital_source_type is None:
        raise AdCPProvenanceDigitalSourceTypeMissingError(field=f"{path}.digital_source_type", details=details)
    if rules.require_synthetic_depiction and claim.synthetic_depiction is None:
        raise AdCPProvenanceSyntheticDepictionMissingError(field=f"{path}.synthetic_depiction", details=details)
    disclosure = claim.disclosure
    if rules.require_disclosure_metadata and (
        disclosure is None or (disclosure.required and not disclosure.jurisdictions)
    ):
        raise AdCPProvenanceDisclosureMissingError(field=f"{path}.disclosure", details=details)
    if rules.require_embedded_provenance and not claim.embedded_provenance:
        raise AdCPProvenanceEmbeddedMissingError(field=f"{path}.embedded_provenance", details=details)


def _verifiers(
    path: str, claim: Provenance, accepted: list[AcceptedVerifier], details: EntityRefDetails
) -> Iterator[str]:
    """core/creative-policy.json: check every nomination before allowing any request."""
    groups: tuple[tuple[str, Iterable[EmbeddedProvenanceItem | Watermark] | None], ...] = (
        ("embedded_provenance", claim.embedded_provenance),
        ("watermarks", claim.watermarks),
    )
    for name, layers in groups:
        for index, layer in enumerate(layers or []):
            if layer.verify_agent is None:
                continue
            try:
                nominated = canonical_agent_url(layer.verify_agent.agent_url)
            except ValueError:
                nominated = ""
            matches = [entry for entry in accepted if canonical_agent_url(entry.agent_url) == nominated]
            if not matches or not nominated.startswith("https://"):
                raise AdCPProvenanceVerifierNotAcceptedError(
                    field=f"{path}.{name}[{index}].verify_agent.agent_url", details=details
                )
            # Only the seller picks routing and feature. Marker presence alone does
            # not contradict a digital source type (provenance_enforcement).
            for entry in matches:
                if entry.providers and layer.provider.casefold() not in {
                    provider.casefold() for provider in entry.providers
                }:
                    continue
                if entry.feature_id in (None, "ai_generated"):
                    yield str(entry.agent_url)
                else:
                    logger.info("Skipping unsupported provenance feature %s", entry.feature_id)


def _evaluate(
    url: str, arguments: dict[str, Any], claim: Provenance, path: str, tenant_id: str
) -> list[CreativeAuditObservation]:
    from src.core.creative_agent_registry import get_creative_features

    response = run_async_in_sync_context(get_creative_features(url, arguments, tenant_id=tenant_id))
    matches = [result for result in response.results if result.feature_id == "ai_generated"]
    if not matches:
        raise AdCPConfigurationError()
    if len(matches) != 1 or not isinstance(matches[0].value, bool):
        raise AdCPServiceUnavailableError()
    result = matches[0]
    # docs/governance/creative/provenance-verification.mdx, seller enforcement example.
    if (
        claim.digital_source_type == "digital_capture"
        and result.value is True
        and result.confidence is not None
        and result.confidence >= 0.9
    ):
        raise AdCPProvenanceClaimContradictedError(
            field=f"{path}.digital_source_type",
            details=ProvenanceContradictionDetails(
                agent_url=url,
                feature_id=result.feature_id,
                claimed_value=claim.digital_source_type,
                observed_value=result.value,
                confidence=result.confidence,
            ),
        )
    if result.value is True and (result.confidence is None or result.confidence < 0.9):
        logger.info("Provenance detection did not reach the contradiction threshold")
    return response.audit_observations or []


def _manifest(identity: CreativeFormatIdentity, assets: dict[str, Any], provenance: Any) -> dict[str, Any]:
    """Project the same verification input from a submitted or stored creative."""
    manifest: dict[str, Any] = {"assets": {k: getattr(v, "root", v) for k, v in assets.items()}}
    if identity.assertion is not None:
        manifest["format_id"] = identity.assertion
    else:
        manifest["format_kind"] = identity.kind
    if identity.option is not None:
        manifest["format_option_ref"] = identity.option.document
    if provenance is not None:
        manifest["provenance"] = provenance
    return manifest


def _settings(policy: dict[str, Any]) -> tuple[ProvenanceRequirements | None, list[AcceptedVerifier]]:
    try:
        rules = (
            ProvenanceRequirements.model_validate(policy.get("provenance_requirements") or {})
            if policy.get("provenance_required")
            else None
        )
        if "accepted_verifiers" not in policy:
            return rules, []
        entries = policy["accepted_verifiers"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("Expected a non-empty verifier list")
        accepted = [AcceptedVerifier.model_validate(entry, extra="forbid") for entry in entries]
        for entry in accepted:
            if not canonical_agent_url(entry.agent_url).startswith("https://"):
                raise ValueError("A verifier must use HTTPS")
    except (ValueError, TypeError) as exc:
        raise AdCPConfigurationError(internal_detail=exc) from exc
    return rules, accepted


@dataclass
class _Evaluation:
    url: str
    target: dict[str, Any]
    claim: Provenance
    path: str
    reference: str | None


@dataclass
class _Plan:
    creative: Any
    manifest: dict[str, Any]
    calls: dict[tuple[str, str], _Evaluation] = field(default_factory=dict)

    def require(self, policy: dict[str, Any], product_id: str | None, reference: str | None) -> None:
        """Check every pointer, but grade only effective claims (core/provenance.json)."""
        rules, accepted = _settings(policy)
        claims = list(_claims(self.manifest))
        details = EntityRefDetails(creative_id=self.creative.creative_id, product_id=product_id)
        try:
            if rules is not None and not claims:
                raise AdCPProvenanceRequiredError(field="provenance", details=details)
            # Asset overrides may hide the entire parent from evaluation. They
            # do not remove its pointers from the submitted document.
            if (
                accepted
                and self.manifest.get("provenance") is not None
                and not any(path == "provenance" for path, _, _ in claims)
            ):
                parent = Provenance.model_validate(self.manifest["provenance"])
                list(_verifiers("provenance", parent, accepted, details))
            for path, claim, target in claims:
                if rules is not None:
                    _require_fields(path, claim, rules, details)
                # No published list means no nomination restriction and no
                # authority to contact a verifier on this product's behalf.
                if accepted:
                    for url in _verifiers(path, claim, accepted, details):
                        self.calls.setdefault(
                            (canonical_agent_url(url), path), _Evaluation(url, target, claim, path, reference)
                        )
        except AdCPSalesAgentError as exc:
            if reference is not None:
                exc.field = reference
            raise

    def evaluate(self, repo: "CreativeRepository", *, sandbox: bool) -> dict[str, Any]:
        """Reuse only a completed check of exactly this content and verifier set."""
        if not self.calls or sandbox:
            return {}
        return repo.outbound(self._verify) or {}

    def _verify(self) -> dict[str, Any]:
        from src.core.creative_agent_registry import verification_arguments

        tenant_id = self.creative.tenant_id
        requests = [
            (call, verification_arguments(call.url, "ai_generated", call.target, tenant_id=tenant_id))
            for call in self.calls.values()
        ]
        fingerprint = canonical_payload_hash({"evaluations": sorted(args["idempotency_key"] for _, args in requests)})
        data = self.creative.data or {}
        receipt = data.get("provenance_receipt")
        now = datetime.now(UTC)
        if receipt and receipt["key"] == fingerprint and datetime.fromisoformat(receipt["expires"]) > now:
            return {k: data[k] for k in ("audit_observations", "provenance_receipt") if k in data}

        observations = []
        for call, arguments in requests:
            try:
                observations.extend(_evaluate(call.url, arguments, call.claim, call.path, tenant_id))
            except AdCPSalesAgentError as exc:
                if call.reference is not None:
                    exc.field = call.reference
                raise
        # Bound local reuse to the minimum replay window in get_creative_features.
        result: dict[str, Any] = {
            "provenance_receipt": {"key": fingerprint, "expires": (now + timedelta(hours=24)).isoformat()}
        }
        if observations:
            result["audit_observations"] = audit_records(observations)
        return result


def check_upload(
    creative: LegacyCreativeAsset,
    policies: Iterable[dict[str, Any]],
    *,
    existing: Any,
    identity: CreativeFormatIdentity,
    repo: "CreativeRepository",
    sandbox: bool,
) -> dict[str, Any]:
    plan = _Plan(existing, _manifest(identity, creative.assets or {}, creative.provenance))
    for policy in policies:
        plan.require(policy, None, None)
    return plan.evaluate(repo, sandbox=sandbox)


class AssignmentChecks:
    """Collect all local assignment checks before dispatching a single evaluation."""

    def __init__(self) -> None:
        self.plans: dict[str, _Plan] = {}

    def add(self, creative: Any, product: Any, *, reference: str | None = None) -> None:
        policy = product.creative_policy or {}
        data = creative.data or {}
        if not policy and not data.get("provenance_receipt"):
            return
        if creative.creative_id not in self.plans:
            self.plans[creative.creative_id] = _Plan(
                creative,
                _manifest(CreativeFormatIdentity.from_row(creative), data.get("assets") or {}, data.get("provenance")),
            )
        self.plans[creative.creative_id].require(policy, product.product_id, reference)

    def run(self, repo: "CreativeRepository", *, sandbox: bool) -> None:
        for plan in self.plans.values():
            evidence = plan.evaluate(repo, sandbox=sandbox)
            if not sandbox and not repo.is_preview:
                repo.record_verification(plan.creative, evidence)
