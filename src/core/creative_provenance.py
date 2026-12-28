"""Seller provenance checks for uploads and later package assignments (AdCP 3.2.7)."""

from collections.abc import Iterable, Iterator
from typing import Any

from adcp.types.domains.core.creative_policy import AcceptedVerifier, ProvenanceRequirements
from adcp.types.domains.core.provenance import EmbeddedProvenanceItem, Provenance, Watermark
from adcp.types.domains.creative.audit_observation import CreativeAuditObservation
from adcp.types.legacy import LegacyCreativeAsset
from pydantic import ValidationError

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
    AdCPServiceUnavailableError,
)
from src.core.schemas import CreativeFormatIdentity, canonical_agent_url
from src.core.validation_helpers import run_async_in_sync_context


def library_policy(policies: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Until adcp#9873 settles standalone sync, enforce only a uniform catalog policy.

    Include unrestricted products. Discovery order and a union of verifier lists are
    both unsafe ways to select a verifier for an unassigned library item.
    """
    common = None
    for policy in policies:
        current = {
            key: policy.get(key) for key in ("provenance_required", "provenance_requirements", "accepted_verifiers")
        }
        if common is not None and current != common:
            return None
        common = current
    return common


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
                if entry.providers and layer.provider not in entry.providers:
                    continue
                if entry.feature_id in (None, "ai_generated"):
                    yield str(entry.agent_url)


def _evaluate(
    url: str, manifest: dict[str, Any], claim: Provenance, path: str, tenant_id: str
) -> list[CreativeAuditObservation]:
    from src.core.creative_agent_registry import get_creative_features

    response = run_async_in_sync_context(get_creative_features(url, "ai_generated", manifest, tenant_id=tenant_id))
    matches = [result for result in response.results if result.feature_id == "ai_generated"]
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
    return response.audit_observations or []


def check_provenance_policy(
    manifest: dict[str, Any],
    policies: Iterable[dict[str, Any]],
    *,
    creative_id: str,
    tenant_id: str,
    dry_run: bool = False,
) -> list[CreativeAuditObservation]:
    """Finish local checks across the entire submission before any billable evaluation."""
    details = EntityRefDetails(creative_id=creative_id)
    claims = list(_claims(manifest))
    calls: dict[tuple[str, str], tuple[Provenance, dict[str, Any]]] = {}
    for policy in policies:
        required = policy.get("provenance_required")
        if required and not claims:
            raise AdCPProvenanceRequiredError(field="provenance", details=details)
        try:
            rules = (
                ProvenanceRequirements.model_validate(policy.get("provenance_requirements") or {}) if required else None
            )
            accepted = [AcceptedVerifier.model_validate(entry) for entry in policy.get("accepted_verifiers") or []]
        except ValidationError as exc:
            raise AdCPConfigurationError(internal_detail=exc) from exc
        for path, claim, target in claims:
            if rules is not None:
                _require_fields(path, claim, rules, details)
            for url in _verifiers(path, claim, accepted, details):
                calls[url, path] = claim, target

    observations = []
    if not dry_run:
        for (url, path), (claim, target) in calls.items():
            observations.extend(_evaluate(url, target, claim, path, tenant_id))
    return observations


def check_upload(
    creative: LegacyCreativeAsset,
    policies: Iterable[dict[str, Any]],
    *,
    creative_id: str,
    tenant_id: str,
    dry_run: bool,
) -> list[CreativeAuditObservation]:
    manifest = {
        key: getattr(creative, key)
        for key in ("format_id", "format_kind", "format_option_ref", "provenance")
        if getattr(creative, key) is not None
    }
    manifest["assets"] = {key: getattr(value, "root", value) for key, value in creative.assets.items()}
    return check_provenance_policy(manifest, policies, creative_id=creative_id, tenant_id=tenant_id, dry_run=dry_run)


def check_assignment(
    creative: Any,
    products: Iterable[Any],
    *,
    local_only: bool,
    prior_policies: Iterable[dict[str, Any]] = (),
) -> None:
    """Recheck a library creative against its destination products before committing."""
    # A product without a verifier list grants no authority to send this creative
    # elsewhere, even when another destination would accept the nominated agent.
    policies = [product.creative_policy or {} for product in products]
    policies.extend(prior_policies)
    if not policies:
        return
    data = creative.data or {}
    if not any(p.get("provenance_required") for p in policies) and not (data.get("provenance") or data.get("assets")):
        return
    identity = CreativeFormatIdentity.from_row(creative)
    manifest = {"assets": data.get("assets") or {}}
    if identity.assertion is not None:
        manifest["format_id"] = identity.assertion
    else:
        manifest["format_kind"] = identity.kind
        if identity.option is not None:
            manifest["format_option_ref"] = identity.option.document
    if data.get("provenance") is not None:
        manifest["provenance"] = data["provenance"]
    observations = check_provenance_policy(
        manifest, policies, creative_id=creative.creative_id, tenant_id=creative.tenant_id, dry_run=local_only
    )
    if observations:
        creative.data = {**data, "audit_observations": audit_records(observations)}
