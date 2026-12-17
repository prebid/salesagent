"""Declared occurrences on the selected serving assets, before GAM wrapping/escaping.

AdCP's pinned universal-macros contract authorizes exact occurrence operations,
not token spelling. This module has no clock, value source or platform lookup.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from adcp.types.domains.core.assets.asset_union import MacroEncoding as LibraryAssetMacroEncoding
from adcp.types.domains.core.assets.asset_union import MacroTranslationTarget as LibraryAssetMacroTranslationTarget
from adcp.types.domains.core.macro_declaration import MacroDeclaration as LibraryMacroDeclaration
from adcp.types.domains.core.macro_encoding import MacroEncoding as LibraryMacroEncoding
from adcp.types.domains.core.macro_resolution_capability import (
    MacroProcessingCapability as LibraryMacroProcessingCapability,
)
from adcp.types.domains.core.macro_resolution_result import MacroResolutionResult as LibraryMacroResolutionResult
from adcp.types.domains.core.macro_translation_target import MacroTranslationTarget as LibraryMacroTranslationTarget
from adcp.types.domains.enums.macro_resolution_reason import MacroResolutionReason

from src.adapters.gam.utils.macros import RESOLVER_IDENTITY_FIELDS, gam_macro_capabilities
from src.core.traffic_carrier import CreativeToTraffic, TrafficMacroAsset


@dataclass(frozen=True)
class MacroAssetPlan:
    """Processed source fields and the contracts retained for downstream resolution."""

    fields: Mapping[str, str]
    asset: TrafficMacroAsset
    results: tuple[LibraryMacroResolutionResult, ...]


def _encoding(value: LibraryMacroEncoding | LibraryAssetMacroEncoding) -> tuple[str, int]:
    return str(value.kind), value.depth


def _target_identity(
    value: LibraryMacroTranslationTarget | LibraryAssetMacroTranslationTarget | None,
) -> tuple[object, ...] | None:
    if value is None:
        return None
    identity = tuple(str(getattr(value, name)) for name in ("token", *RESOLVER_IDENTITY_FIELDS))
    return (*identity, _encoding(value.encoding))


def _match_capability(
    declaration: LibraryMacroDeclaration, capabilities: Sequence[LibraryMacroProcessingCapability]
) -> tuple[MacroResolutionReason | None, tuple[LibraryMacroEncoding, ...]]:
    """Progressively match exact tuples, so a failed axis retains its standard reason."""
    candidates = list(capabilities)
    axes = (
        (("dialect",), MacroResolutionReason.dialect_unsupported),
        (("dialect_namespace",), MacroResolutionReason.namespace_mismatch),
        (("dialect_revision",), MacroResolutionReason.revision_mismatch),
        (("dialect_semantic", "mapping_status", "universal_semantic"), MacroResolutionReason.semantic_unsupported),
        (("operation",), MacroResolutionReason.operation_unsupported),
        (("performed_by",), MacroResolutionReason.resolver_mismatch),
    )
    for names, reason in axes:
        candidates = [
            candidate
            for candidate in candidates
            if all(str(getattr(candidate, name)) == str(getattr(declaration, name)) for name in names)
        ]
        if not candidates:
            return reason, ()
    context = str(declaration.location.context)
    candidates = [candidate for candidate in candidates if context in map(str, candidate.supported_contexts)]
    if not candidates:
        return MacroResolutionReason.context_unsupported, ()
    return _match_encoding(declaration, candidates)


def _match_encoding(
    declaration: LibraryMacroDeclaration, candidates: Sequence[LibraryMacroProcessingCapability]
) -> tuple[MacroResolutionReason | None, tuple[LibraryMacroEncoding, ...]]:
    """Keep exact advertised encoding candidates; never infer a maximum depth."""
    if declaration.operation == "translate_to_native":
        if _encoding(declaration.encoding) != ("none", 0):
            return MacroResolutionReason.encoding_unsupported, ()
        if not any(
            _target_identity(candidate.translation_target) == _target_identity(declaration.translation_target)
            for candidate in candidates
        ):
            return MacroResolutionReason.ambiguous_mapping, ()
        return None, ()
    profiles = {
        _encoding(profile): profile for candidate in candidates for profile in candidate.supported_encodings or ()
    }
    if _encoding(declaration.encoding) not in profiles:
        return MacroResolutionReason.encoding_unsupported, tuple(profiles.values())
    return None, tuple(profiles.values())


def _target_declaration(declaration: LibraryMacroDeclaration) -> LibraryMacroDeclaration:
    target = declaration.translation_target
    assert target is not None  # The matched translation capability has an exact target contract.
    values = {
        name: getattr(target, name)
        for name in ("token", *RESOLVER_IDENTITY_FIELDS, "encoding")
        if getattr(target, name) is not None
    }
    return LibraryMacroDeclaration.model_validate(
        {
            **values,
            "declaration_id": declaration.declaration_id,
            "operation": target.next_operation,
            "location": declaration.location,
            "required": declaration.required,
            "unavailable_behavior": declaration.unavailable_behavior,
        },
        from_attributes=True,
    )


def _match_layers(
    declaration: LibraryMacroDeclaration, product: Sequence[LibraryMacroProcessingCapability]
) -> tuple[MacroResolutionReason | None, tuple[LibraryMacroEncoding, ...]]:
    """Both seller and selected product must advertise this exact contract."""
    for ceiling in (gam_macro_capabilities(), product):
        reason, encodings = _match_capability(declaration, ceiling)
        if reason:
            return reason, encodings
    return None, ()


def _classification(
    declaration: LibraryMacroDeclaration, product: Sequence[LibraryMacroProcessingCapability]
) -> tuple[str, MacroResolutionReason, tuple[LibraryMacroEncoding, ...]]:
    if declaration.operation == "preserve":
        preserved_reason = (
            MacroResolutionReason.preserved_unknown
            if declaration.dialect == "unknown"
            else MacroResolutionReason.preserved_for_downstream
        )
        return "preserved_for_downstream", preserved_reason, ()
    reason, encodings = _match_layers(declaration, product)
    if reason is None and declaration.operation == "translate_to_native":
        reason, encodings = _match_layers(_target_declaration(declaration), product)
    if reason:
        return "unsupported", reason, encodings
    # The seller translates only. A matching source-ad-server operation is handed
    # downstream intact; no local value or another actor's substitution is invented.
    return "resolvable", MacroResolutionReason.capability_match, ()


def _span(declaration: LibraryMacroDeclaration, fields: Mapping[str, str]) -> tuple[int, int] | None:
    source = fields.get(str(declaration.location.field), "")
    matches = tuple(re.finditer(re.escape(declaration.token), source))
    occurrence = declaration.location.occurrence
    return matches[occurrence].span() if occurrence < len(matches) else None


def _ambiguous(declarations: Sequence[LibraryMacroDeclaration], spans: Sequence[tuple[int, int] | None]) -> set[int]:
    counts = Counter(declaration.declaration_id for declaration in declarations)
    ambiguous = {
        index
        for index, declaration in enumerate(declarations)
        if counts[declaration.declaration_id] > 1 or spans[index] is None
    }
    # Declared occurrences are normally few. This bounded O(n²) overlap check
    # can become a per-field interval sweep if large macro manifests warrant it.
    for index, first in enumerate(declarations):
        for other in range(index):
            a, b = spans[index], spans[other]
            if (
                a is not None
                and b is not None
                and first.location.field == declarations[other].location.field
                and a[0] < b[1]
                and b[0] < a[1]
            ):
                ambiguous.update((index, other))
    return ambiguous


def _result(
    declaration: LibraryMacroDeclaration,
    path: str,
    status: str,
    reason: MacroResolutionReason,
    encodings: tuple[LibraryMacroEncoding, ...],
) -> LibraryMacroResolutionResult:
    values = {
        name: getattr(declaration, name)
        for name in (
            "declaration_id",
            "token",
            *RESOLVER_IDENTITY_FIELDS,
            "operation",
            "required",
            "unavailable_behavior",
        )
        if getattr(declaration, name) is not None
    }
    if encodings:
        values["matched_encodings"] = list(encodings)
    return LibraryMacroResolutionResult.model_validate(
        {**values, "asset_path": path, "requested_encoding": declaration.encoding, "status": status, "reason": reason},
        from_attributes=True,
    )


def plan_macro_asset(
    fields: Mapping[str, str], asset: TrafficMacroAsset, product: Sequence[LibraryMacroProcessingCapability]
) -> MacroAssetPlan:
    """Apply authorized operations at ORIGINAL offsets once; never recurse into emitted tokens."""
    spans = tuple(_span(declaration, fields) for declaration in asset.declarations)
    ambiguous = _ambiguous(asset.declarations, spans)
    results = []
    emitted = list(asset.declarations)
    edits: dict[str, list[tuple[int, int, str]]] = {}
    for index, declaration in enumerate(asset.declarations):
        status, reason, encodings = (
            ("ambiguous", MacroResolutionReason.ambiguous_mapping, ())
            if index in ambiguous
            else _classification(declaration, product)
        )
        results.append(_result(declaration, asset.asset_path, status, reason, encodings))
        if (
            status == "resolvable"
            and declaration.operation == "translate_to_native"
            and declaration.performed_by == "seller"
        ):
            emitted[index] = _target_declaration(declaration)
            span = spans[index]
            assert span is not None  # A resolvable occurrence passed source/overlap validation.
            edits.setdefault(str(declaration.location.field), []).append((*span, emitted[index].token))
    output = dict(fields)
    for field, replacements in edits.items():
        for start, end, token in sorted(replacements, reverse=True):
            output[field] = output[field][:start] + token + output[field][end:]
    return MacroAssetPlan(output, asset.model_copy(update={"declarations": tuple(emitted)}), tuple(results))


def plan_creative_macros(ctt: CreativeToTraffic) -> tuple[CreativeToTraffic, tuple[LibraryMacroResolutionResult, ...]]:
    """Process the selected representation and URL assets through the same declared operation."""
    results: list[LibraryMacroResolutionResult] = []
    updates: dict[str, Any] = {}
    representation = ctt.representation
    if asset := representation.macro_asset:
        fields = {
            str(declaration.location.field): value
            for declaration in asset.declarations
            if isinstance(value := getattr(representation, declaration.location.field, None), str)
        }
        plan = plan_macro_asset(fields, asset, ctt.macro_resolution_capabilities)
        results.extend(plan.results)
        updates["representation"] = representation.model_copy(update={**plan.fields, "macro_asset": plan.asset})
    if asset := ctt.clickthrough_macro_asset:
        plan = plan_macro_asset({"url": ctt.clickthrough_url or ""}, asset, ctt.macro_resolution_capabilities)
        results.extend(plan.results)
        updates.update(clickthrough_url=plan.fields["url"], clickthrough_macro_asset=plan.asset)
    trackers = list(ctt.impression_tracker_urls)
    tracker_assets = list(ctt.impression_tracker_macro_assets)
    for index, asset in enumerate(tracker_assets):
        if asset is not None:
            plan = plan_macro_asset({"url": trackers[index]}, asset, ctt.macro_resolution_capabilities)
            results.extend(plan.results)
            trackers[index], tracker_assets[index] = plan.fields["url"], plan.asset
    if tracker_assets:
        updates.update(impression_tracker_urls=tuple(trackers), impression_tracker_macro_assets=tuple(tracker_assets))
    return ctt.model_copy(update=updates), tuple(results)
