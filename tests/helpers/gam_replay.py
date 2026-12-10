"""Independent replay of validated native SOAP observations into the existing stand-in."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from googleads.errors import GoogleAdsServerFault
from lxml import etree

from scripts.audit.compare_payloads import ABSENT, ValueDifference, ValuePath, _display_value, value_differences
from tests.helpers.gam_wsdl import (
    MODELED_OPERATIONS,
    DecodedBody,
    decode_body,
    render_body,
    render_outcome,
    request_arguments,
    validate_request,
    wire_value,
)

if TYPE_CHECKING:
    from tests.helpers.gam_capture import CapturedOperation
    from tests.helpers.gam_contract import GamContract

_ASSET_URL = re.compile(r"//s0\.2mdn\.net/dfp/([0-9]+)/([0-9]+)/[0-9]+/index\.html")


class EntityKind(StrEnum):
    ORDER = "order"
    LINE_ITEM = "line-item"
    CREATIVE = "creative"
    ASSET = "asset"
    ASSET_URL = "asset-url"
    ASSOCIATION = "association"
    TARGETING_KEY = "targeting-key"
    TARGETING_VALUE = "targeting-value"
    ADVERTISER = "advertiser"
    AD_UNIT = "ad-unit"
    USER = "user"
    NETWORK = "network"


type EntityIdentifier = int | str | tuple[int, int]


@dataclass(frozen=True)
class EntityRef:
    """Keep schema-string ad-unit IDs distinct from longs and actual LICA pairs."""

    kind: EntityKind
    identifier: EntityIdentifier


@dataclass(frozen=True)
class IdentityFact:
    """Authored facts and typed parents retained independently on each target."""

    reference: EntityRef
    authored_key: Mapping[str, object]
    parents: Mapping[str, EntityRef] = field(default_factory=dict)
    immutable: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class IdentityCorrespondence:
    forward: Mapping[EntityRef, EntityRef]
    reverse: Mapping[EntityRef, EntityRef]


class CorrespondenceError(ValueError):
    def __init__(
        self,
        reason: str,
        path: ValuePath,
        expected: object,
        actual: object,
        differences: tuple[ValueDifference, ...] = (),
    ) -> None:
        message = f"{reason} at {path!r}: expected {_display_value(expected)}, actual {_display_value(actual)}"
        if differences:
            first_path, was, now = differences[0]
            message += (
                f"\nfirst differing field {first_path!r}: expected {_display_value(was)}, actual {_display_value(now)}"
            )
        super().__init__(message)
        self.path = path
        self.expected = expected
        self.actual = actual
        self.differences = differences


def _reference_path(reference: EntityRef) -> ValuePath:
    identifier = reference.identifier
    return (str(reference.kind), *(identifier if isinstance(identifier, tuple) else (identifier,)))


def _schema_identifier(kind: EntityKind, value: object, path: ValuePath) -> EntityIdentifier:
    if not isinstance(kind, EntityKind):
        raise CorrespondenceError("unknown entity kind", path, EntityKind, kind)
    if kind == EntityKind.AD_UNIT:
        # Selected LineItemService AdUnitTargeting.adUnitId is xsd:string.
        if type(value) is str:
            return value
    elif kind == EntityKind.ASSET_URL:
        if type(value) is str and _ASSET_URL.fullmatch(value):
            return value
    elif kind == EntityKind.ASSOCIATION:
        if isinstance(value, tuple) and len(value) == 2:
            first: object = value[0]
            second: object = value[1]
            if type(first) is int and type(second) is int:
                return first, second
    elif type(value) is int:
        return value
    raise CorrespondenceError("identifier differs from its declared schema kind", path, kind, value)


def _asset_url_parents(url: object, advertiser_id: object) -> dict[str, EntityRef]:
    path = ("html5Asset", "assetUrl")
    match = _ASSET_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise CorrespondenceError("invalid GAM HTML5 asset URL", path, "served asset URL", url)
    network, advertiser = (int(part) for part in match.groups())
    if advertiser != advertiser_id:
        raise CorrespondenceError("asset URL belongs to a different advertiser", path, advertiser_id, advertiser)
    return {
        "network": EntityRef(EntityKind.NETWORK, network),
        "advertiser": EntityRef(EntityKind.ADVERTISER, advertiser),
    }


def _validate_reference(reference: EntityRef, path: ValuePath) -> None:
    _schema_identifier(reference.kind, reference.identifier, path)


def _parent_error(side: str, fact: IdentityFact, name: str, parent: EntityRef) -> CorrespondenceError:
    return CorrespondenceError(
        "unresolved parent", (side, *_reference_path(fact.reference), "parents", name), parent, ABSENT
    )


def _validate_association(fact: IdentityFact, side: str) -> None:
    component_kinds = {"lineItemId": EntityKind.LINE_ITEM, "creativeId": EntityKind.CREATIVE}
    if fact.parents.keys() != component_kinds.keys() or any(
        fact.parents[name].kind != kind for name, kind in component_kinds.items()
    ):
        raise CorrespondenceError(
            "association requires its actual typed components",
            (side, *_reference_path(fact.reference), "parents"),
            component_kinds,
            fact.parents,
        )
    pair = tuple(fact.parents[name].identifier for name in component_kinds)
    if pair != fact.reference.identifier:
        raise CorrespondenceError(
            "association identity differs from its components",
            (side, *_reference_path(fact.reference)),
            pair,
            fact.reference.identifier,
        )


def _inventory(facts: Sequence[IdentityFact], side: str) -> dict[EntityRef, IdentityFact]:
    for fact in facts:
        _validate_reference(fact.reference, (side, *_reference_path(fact.reference)))
    counts = Counter(fact.reference for fact in facts)
    for reference, count in counts.items():
        if count != 1:
            raise CorrespondenceError("duplicate identity", (side, *_reference_path(reference)), 1, count)
    inventory = {fact.reference: fact for fact in facts}
    for fact in facts:
        if not fact.authored_key and fact.reference.kind != EntityKind.ASSOCIATION:
            raise CorrespondenceError(
                "missing authored key", (side, *_reference_path(fact.reference), "authored_key"), "authored key", ABSENT
            )
        for name, parent in fact.parents.items():
            _validate_reference(parent, (side, *_reference_path(fact.reference), "parents", name))
            if parent not in inventory:
                raise _parent_error(side, fact, name, parent)
        if fact.reference.kind == EntityKind.ASSOCIATION:
            _validate_association(fact, side)
    return inventory


def _fact_value(fact: IdentityFact, parents: Mapping[str, EntityRef]) -> dict[str, object]:
    return {"authored_key": dict(fact.authored_key), "parents": dict(parents), "immutable": dict(fact.immutable)}


def _counterpart(
    fact: IdentityFact, candidates: Sequence[IdentityFact], forward: Mapping[EntityRef, EntityRef]
) -> EntityRef:
    expected = _fact_value(fact, {name: forward[parent] for name, parent in fact.parents.items()})
    comparisons = [
        (candidate, value_differences(expected, _fact_value(candidate, candidate.parents))) for candidate in candidates
    ]
    matches = [candidate.reference for candidate, differences in comparisons if not differences]
    path = ("objects", *_reference_path(fact.reference), "candidates")
    if len(matches) > 1:
        raise CorrespondenceError("ambiguous counterpart", path, 1, tuple(matches))
    if not matches:
        raise CorrespondenceError(
            "missing counterpart",
            path,
            fact.reference,
            tuple(candidate.reference for candidate in candidates) if candidates else ABSENT,
            tuple(difference for _, differences in comparisons for difference in differences),
        )
    return matches[0]


def build_correspondence(observed: Sequence[IdentityFact], replayed: Sequence[IdentityFact]) -> IdentityCorrespondence:
    """Establish a complete bijection from authored facts, never array position."""
    _inventory(observed, "observed")
    actual = _inventory(replayed, "replayed")
    forward: dict[EntityRef, EntityRef] = {}
    reverse: dict[EntityRef, EntityRef] = {}
    pending = list(observed)
    # Per-case populations are small. O(n²) scans retain every candidate; for a
    # large census, index strict typed fact views while preserving multiplicity.
    while pending:
        ready = [fact for fact in pending if all(parent in forward for parent in fact.parents.values())]
        if not ready:
            fact = pending[0]
            name, parent = next((name, parent) for name, parent in fact.parents.items() if parent not in forward)
            raise _parent_error("observed", fact, name, parent)
        for fact in ready:
            counterpart = _counterpart(
                fact, [item for item in replayed if item.reference.kind == fact.reference.kind], forward
            )
            if counterpart in reverse:
                raise CorrespondenceError(
                    "ambiguous reused counterpart",
                    ("objects", *_reference_path(counterpart)),
                    1,
                    (reverse[counterpart], fact.reference),
                )
            forward[fact.reference] = counterpart
            reverse[counterpart] = fact.reference
        pending = [fact for fact in pending if fact.reference not in forward]
    for reference in actual:
        if reference not in reverse:
            raise CorrespondenceError("extra counterpart", ("objects", *_reference_path(reference)), ABSENT, reference)
    return IdentityCorrespondence(MappingProxyType(forward), MappingProxyType(reverse))


@dataclass(frozen=True)
class ReferencePath:
    """One schema-/case-declared ID and, for wire leaves, its paired lexical text."""

    path: ValuePath
    kind: EntityKind
    lexical_path: ValuePath | None = None
    numeric_string: bool = False


type _ReferencePattern = tuple[str | None, ...]

# Selected WSDL declarations, shared by request conversion and raw-row parity.
# None expands a repeated field at its actual positions; it never sorts rows.
_REFERENCE_FIELDS: dict[EntityKind, tuple[tuple[_ReferencePattern, EntityKind], ...]] = {
    EntityKind.ORDER: (
        (("id",), EntityKind.ORDER),
        (("advertiserId",), EntityKind.ADVERTISER),
        (("creatorId",), EntityKind.USER),
        (("traffickerId",), EntityKind.USER),
        (("secondaryTraffickerIds", None), EntityKind.USER),
        (("salespersonId",), EntityKind.USER),
        (("secondarySalespersonIds", None), EntityKind.USER),
    ),
    EntityKind.LINE_ITEM: (
        (("id",), EntityKind.LINE_ITEM),
        (("orderId",), EntityKind.ORDER),
        (("targeting", "inventoryTargeting", "targetedAdUnits", None, "adUnitId"), EntityKind.AD_UNIT),
        (("targeting", "inventoryTargeting", "excludedAdUnits", None, "adUnitId"), EntityKind.AD_UNIT),
    ),
    EntityKind.CREATIVE: (
        (("id",), EntityKind.CREATIVE),
        (("advertiserId",), EntityKind.ADVERTISER),
        (("html5Asset", "assetId"), EntityKind.ASSET),
        (("html5Asset", "assetUrl"), EntityKind.ASSET_URL),
    ),
    EntityKind.ASSET: (),
    EntityKind.ASSET_URL: (),
    EntityKind.ASSOCIATION: ((("lineItemId",), EntityKind.LINE_ITEM), (("creativeId",), EntityKind.CREATIVE)),
    EntityKind.TARGETING_KEY: ((("id",), EntityKind.TARGETING_KEY),),
    EntityKind.TARGETING_VALUE: (
        (("id",), EntityKind.TARGETING_VALUE),
        (("customTargetingKeyId",), EntityKind.TARGETING_KEY),
    ),
    EntityKind.ADVERTISER: ((("id",), EntityKind.ADVERTISER),),
    EntityKind.AD_UNIT: ((("id",), EntityKind.AD_UNIT),),
    EntityKind.USER: ((("id",), EntityKind.USER),),
    EntityKind.NETWORK: ((("id",), EntityKind.NETWORK),),
}


# Selected WSDL: Order.totalBudget is readonly/calculated; LineItem.status is
# readonly ComputedStatus. fd69133e observed 5e9->0 and READY->DRAFT. These are
# not immutable identity evidence. Original bodies/full diffs stay untouched.
_SERVER_MANAGED_CREATION_FIELDS = {
    EntityKind.ORDER: frozenset({"totalBudget"}),
    EntityKind.LINE_ITEM: frozenset({"status"}),
}


def _expand_reference(value: object, pattern: _ReferencePattern, prefix: ValuePath) -> list[ValuePath]:
    if not pattern:
        return [prefix]
    part, *rest = pattern
    if part is None:
        if not isinstance(value, (list, tuple)):
            raise CorrespondenceError("expected repeated reference field", prefix, "ordered array", value)
        return [
            path for index, item in enumerate(value) for path in _expand_reference(item, tuple(rest), (*prefix, index))
        ]
    if not isinstance(value, dict):
        raise CorrespondenceError("expected reference record", prefix, "record", value)
    if part not in value:
        return []
    return _expand_reference(value[part], tuple(rest), (*prefix, part))


def reference_paths(
    kind: EntityKind, row: object, *, wire: bool = True, prefix: ValuePath = ()
) -> tuple[ReferencePath, ...]:
    """Expand shared selected-schema ID/reference fields at their actual positions."""
    return tuple(
        ReferencePath((*path, "$value"), reference_kind, (*path, "$text"))
        if wire
        else ReferencePath(path, reference_kind)
        for pattern, reference_kind in _REFERENCE_FIELDS[kind]
        for path in _expand_reference(row, pattern, prefix)
    )


def configured_reference_facts(
    advertiser_id: int, ad_unit_id: str, *, network_id: int | None = None
) -> tuple[IdentityFact, ...]:
    """External identities supplied by the independent configured network directory."""
    facts = (
        IdentityFact(EntityRef(EntityKind.ADVERTISER, advertiser_id), {"fixture": "configured-advertiser"}),
        IdentityFact(EntityRef(EntityKind.AD_UNIT, ad_unit_id), {"fixture": "configured-ad-unit"}),
    )
    if network_id is not None:
        return (*facts, IdentityFact(EntityRef(EntityKind.NETWORK, network_id), {"role": "current-network"}))
    return facts


@dataclass(frozen=True)
class ReplayIdentities:
    observed: Sequence[IdentityFact]
    replayed: Sequence[IdentityFact]


def _value_at(value: object, path: ValuePath) -> object:
    current = value
    for part in path:
        if isinstance(current, dict) and type(part) is str:
            current = current.get(part, ABSENT)
        elif isinstance(current, (list, tuple)) and type(part) is int and 0 <= part < len(current):
            current = current[part]
        else:
            return ABSENT
    return current


def _declare_replacement(replacements: dict[ValuePath, object], path: ValuePath, value: object) -> None:
    if any(type(part) not in (str, int) for part in path):
        raise CorrespondenceError("unsupported reference path", path, "field/index path", path)
    for existing in replacements:
        if path[: len(existing)] == existing or existing[: len(path)] == path:
            reason = "duplicate" if existing == path else "overlapping"
            raise CorrespondenceError(f"{reason} reference declaration", path, 1, 2)
    replacements[path] = value


def _validate_paired_text(value: object, reference: ReferencePath, identifier: EntityIdentifier) -> None:
    path = reference.lexical_path
    if path is None or not reference.path or reference.path[-1] != "$value" or path != (*reference.path[:-1], "$text"):
        raise CorrespondenceError("lexical reference is not paired with its typed value", reference.path, "$text", path)
    if reference.kind == EntityKind.ASSOCIATION:
        raise CorrespondenceError(
            "composite identity has no scalar lexical field", path, "component references", identifier
        )
    expected = str(identifier)
    actual = _value_at(value, path)
    if type(actual) is not str or actual != expected:
        raise CorrespondenceError("lexical reference differs from its typed identifier", path, expected, actual)


def _reference_replacements(
    value: object, references: Sequence[ReferencePath], mapping: Mapping[EntityRef, EntityRef]
) -> dict[ValuePath, object]:
    replacements: dict[ValuePath, object] = {}
    for reference in references:
        actual = _value_at(value, reference.path)
        if actual is ABSENT:
            raise CorrespondenceError("missing declared reference", reference.path, reference.kind, ABSENT)
        identifier = _reference_identifier(reference, actual)
        source = EntityRef(reference.kind, identifier)
        counterpart = mapping.get(source)
        if counterpart is None:
            raise CorrespondenceError("unresolved typed reference", reference.path, source, ABSENT)
        _declare_replacement(
            replacements,
            reference.path,
            str(counterpart.identifier) if reference.numeric_string else counterpart.identifier,
        )
        if reference.lexical_path is not None:
            _validate_paired_text(value, reference, identifier)
            _declare_replacement(replacements, reference.lexical_path, str(counterpart.identifier))
    return replacements


def _reference_identifier(reference: ReferencePath, value: object) -> EntityIdentifier:
    if reference.numeric_string:
        # NumberValue.value is xsd:string; only the declared ID binding carries a long.
        if (
            reference.kind in (EntityKind.AD_UNIT, EntityKind.ASSOCIATION)
            or type(value) is not str
            or re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value) is None
            or str(int(value)) != value
        ):
            raise CorrespondenceError("invalid typed NumberValue identifier", reference.path, "canonical long", value)
        value = int(value)
    return _schema_identifier(reference.kind, value, reference.path)


def _rewrite_value(value: object, replacements: Mapping[ValuePath, object], path: ValuePath = ()) -> object:
    if path in replacements:
        return replacements[path]
    if isinstance(value, dict):
        return {key: _rewrite_value(item, replacements, (*path, key)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_rewrite_value(item, replacements, (*path, index)) for index, item in enumerate(value)]
        return tuple(items) if isinstance(value, tuple) else items
    return deepcopy(value)


def rewrite_references(
    value: object,
    references: Sequence[ReferencePath],
    correspondence: IdentityCorrespondence,
    *,
    reverse: bool = False,
) -> object:
    """Rewrite only declared typed references, preserving the original value tree."""
    mapping = correspondence.reverse if reverse else correspondence.forward
    replacements = _reference_replacements(value, references, mapping)
    return _rewrite_value(value, replacements)


@dataclass(frozen=True)
class ReplayTrace:
    """Actual return values or actual target faults, in captured call order."""

    event_start: int
    results: tuple[object, ...]
    correspondence: IdentityCorrespondence | None = None


def _provenance(operation: CapturedOperation) -> tuple[object, ...]:
    return (
        operation.boot,
        operation.process,
        operation.writer,
        operation.writer_id,
        operation.scope,
        operation.generation,
        operation.identity,
    )


def _prepare_trace(operations: Sequence[CapturedOperation]) -> list[tuple[CapturedOperation, tuple[object, ...]]]:
    """Finish codec, support and order checks without access to mutable target state."""
    if not operations:
        raise ValueError("cannot replay an empty capture")
    provenance = _provenance(operations[0])
    previous_response = -1
    prepared: list[tuple[CapturedOperation, tuple[object, ...]]] = []
    for operation in operations:
        if _provenance(operation) != provenance:
            raise ValueError("capture writer, scope or generation differs")
        start, end = operation.request_position, operation.response_position
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise ValueError("capture requires integer ordered journal intervals")
        if start <= previous_response:
            raise ValueError("overlapping or unordered capture intervals")
        if operation.operation not in MODELED_OPERATIONS.get(operation.service, ()):
            raise ValueError(f"unsupported replay operation {operation.service}.{operation.operation}")
        request = decode_body(operation.service, operation.operation, operation.request_body)
        args = request_arguments(request)
        reply = decode_body(operation.service, operation.operation, operation.response_body, response=True)
        if reply.fault != operation.fault:
            raise ValueError("captured SOAP outcome differs from its body")
        render_body(operation.service, operation.operation, reply, response=True)
        prepared.append((operation, args))
        previous_response = end
    return prepared


def _entity_kind(service: str, operation: str) -> EntityKind | None:
    # Keep pure correspondence imports independent of the stateful contract harness.
    from tests.helpers.gam_contract import entity_kind

    kind = entity_kind(service, operation)
    return EntityKind(kind) if kind is not None else None


def _statement_references(kind: EntityKind, statement: dict[str, object], prefix: ValuePath) -> list[ReferencePath]:
    from tests.helpers.gam_client import _query_parts

    predicate, _ = _query_parts(statement)
    if not predicate:
        return []
    # The real approved-order caller binds a single typed ID comparison. This
    # deliberately refuses other PQL forms, rather than rewriting query text.
    match = re.fullmatch(r"([A-Za-z]\w*)\s*=\s*:([A-Za-z]\w*)", predicate, re.ASCII)
    if match is None:
        raise CorrespondenceError(
            "unsupported reference-bearing statement", (*prefix, "query"), "typed ID bind", predicate
        )
    name, key = match.groups()
    declared = [reference_kind for pattern, reference_kind in _REFERENCE_FIELDS[kind] if pattern == (name,)]
    values = statement.get("values")
    if len(declared) != 1 or not isinstance(values, list):
        raise CorrespondenceError("unresolved statement reference", prefix, "declared field and bindings", statement)
    positions = [index for index, value in enumerate(values) if isinstance(value, dict) and value.get("key") == key]
    if len(positions) != 1:
        raise CorrespondenceError("ambiguous statement binding", (*prefix, "values"), 1, len(positions))
    index = positions[0]
    value = _value_at(values[index], ("value",))
    if not isinstance(value, dict) or value.get("xsi_type") != "NumberValue":
        raise CorrespondenceError(
            "expected typed NumberValue binding", (*prefix, "values", index), "NumberValue", value
        )
    return [ReferencePath((*prefix, "values", index, "value", "value"), declared[0], numeric_string=True)]


def _request_references(operation: CapturedOperation, args: tuple[object, ...]) -> tuple[ReferencePath, ...]:
    kind = _entity_kind(operation.service, operation.operation)
    if kind is None:
        if args:
            raise CorrespondenceError(
                "request has no declared entity references", (), "reference inventory", operation.service
            )
        return ()
    references: list[ReferencePath] = []
    if operation.operation.startswith(("create", "update")):
        if len(args) != 1 or not isinstance(args[0], list):
            raise CorrespondenceError("unsupported entity request shape", (), "one ordered entity array", args)
        for index, row in enumerate(args[0]):
            references.extend(reference_paths(kind, row, wire=False, prefix=(0, index)))
    else:
        for index, value in enumerate(args):
            if isinstance(value, dict) and "query" in value:
                references.extend(_statement_references(kind, value, (index,)))
    return tuple(references)


def _result_value(decoded: DecodedBody) -> object:
    return _value_at(wire_value(decoded), (f"{decoded.operation}Response", "rval"))


def _wire_reference(kind: EntityKind, row: object) -> EntityRef:
    if kind == EntityKind.ASSOCIATION:
        identifier: object = tuple(_value_at(row, (name, "$value")) for name in ("lineItemId", "creativeId"))
    else:
        identifier = _value_at(row, ("id", "$value"))
    return EntityRef(kind, _schema_identifier(kind, identifier, ("id",)))


def _project_authored(value: object, template: object, *, root: bool = False) -> object:
    """Project only authored fields for identity; full outcome comparison stays separate."""
    if isinstance(template, list):
        if not isinstance(value, list) or len(value) != len(template):
            return ABSENT
        return [_project_authored(actual, expected) for actual, expected in zip(value, template, strict=True)]
    if not isinstance(template, dict) or not isinstance(value, dict):
        return ABSENT
    if "$value" in template:
        return value
    fields = [name for name in template if not name.startswith("$")]
    result = {
        name: actual
        for name, actual in value.items()
        if name.startswith("$") and name != "$order" and (not root or name in ("$type", "$xsi_type"))
    }
    order = value.get("$order")
    if not isinstance(order, list):
        return ABSENT
    tags = {
        _value_at(child, ("$tag",))
        for name in fields
        for child in (template[name] if isinstance(template[name], list) else [template[name]])
    }
    result["$order"] = [name for name in order if name in tags]
    for name in fields:
        result[name] = _project_authored(value.get(name, ABSENT), template[name])
    return result


def align_serving_sizes(kind: EntityKind, row: dict[str, Any]) -> None:
    """The vendor returns unique placeholder/association sizes in either order.

    Preserve every member, including its type, fields, count and metadata. Reused
    dimensions can describe different templates and retain their original order.
    """
    field = {EntityKind.LINE_ITEM: "creativePlaceholders", EntityKind.ASSOCIATION: "sizes"}.get(kind)
    if field is None or field not in row:
        return
    entries = row[field]
    keys: list[tuple[int, int]] = []
    for entry in entries:
        size = entry.get("size", {}) if kind == EntityKind.LINE_ITEM else entry
        width = _value_at(size, ("width", "$value"))
        height = _value_at(size, ("height", "$value"))
        if type(width) is not int or type(height) is not int:
            return
        keys.append((width, height))
    if len(set(keys)) == len(keys):
        row[field] = [entry for _, entry in sorted(zip(keys, entries, strict=True), key=lambda pair: pair[0])]


def _creation_facts(kind: EntityKind, request: DecodedBody, reply: DecodedBody) -> tuple[IdentityFact, ...]:
    payload = _value_at(wire_value(request), (request.operation,))
    templates = (
        [value for name, value in payload.items() if not name.startswith("$")] if isinstance(payload, dict) else []
    )
    actual = _result_value(reply)
    if len(templates) != 1 or not isinstance(templates[0], list) or not isinstance(actual, list):
        raise CorrespondenceError("missing creation population", (), "ordered request and reply arrays", actual)
    inputs = [
        {name: value for name, value in template.items() if name not in _SERVER_MANAGED_CREATION_FIELDS.get(kind, ())}
        for template in templates[0]
    ]
    for row in [*inputs, *actual]:
        align_serving_sizes(kind, row)
    for template in inputs:
        if kind == EntityKind.LINE_ITEM and _value_at(template, ("startDateTimeType", "$value")) == "IMMEDIATELY":
            # The vendor resolves this one instruction into a concrete start.
            del template["startDateTimeType"]
        if kind == EntityKind.CREATIVE and "html5Asset" in template:
            # CreativeAsset.assetByteArray is write-only. The target still receives
            # the original bytes and the complete readback retains all asset fields.
            template["html5Asset"] = {k: v for k, v in template["html5Asset"].items() if k != "assetByteArray"}
    if len(inputs) != len(actual):
        raise CorrespondenceError("creation population differs", (), len(inputs), len(actual))
    facts: list[IdentityFact] = []
    for index, row in enumerate(actual):
        comparisons = [
            (
                template,
                _project_authored(row, template, root=True),
                value_differences(
                    _project_authored(template, template, root=True), _project_authored(row, template, root=True)
                ),
            )
            for template in inputs
        ]
        candidates = [(template, authored) for template, authored, differences in comparisons if not differences]
        if len(candidates) != 1:
            reason = "ambiguous" if candidates else "missing"
            raise CorrespondenceError(
                f"{reason} authored creation counterpart",
                (request.service, request.operation, "rval", index),
                1,
                len(candidates),
                tuple(difference for _, _, differences in comparisons for difference in differences),
            )
        _, authored = candidates[0]
        references = reference_paths(kind, authored)
        parents = {
            repr(reference.path): EntityRef(
                reference.kind, _schema_identifier(reference.kind, _value_at(authored, reference.path), reference.path)
            )
            for reference in references
        }
        if kind == EntityKind.ASSOCIATION:
            parents = {
                name: _wire_reference(reference_kind, {"id": row[name]})
                for name, reference_kind in (("lineItemId", EntityKind.LINE_ITEM), ("creativeId", EntityKind.CREATIVE))
            }
            key: dict[str, object] = {}
        else:
            name = _value_at(row, ("name", "$value"))
            if type(name) is not str:
                raise CorrespondenceError("missing authored creation key", ("name",), "authored name", name)
            key = {"name": name}
        masked = {
            path: None
            for reference in references
            for path in (reference.path, reference.lexical_path)
            if path is not None
        }
        immutable = _rewrite_value(authored, masked)
        assert isinstance(immutable, dict)
        reference = _wire_reference(kind, row)
        facts.append(IdentityFact(reference, key, parents, immutable))
        if kind == EntityKind.CREATIVE and isinstance(row, dict) and "html5Asset" in row:
            asset = row["html5Asset"]
            for field, role in (("assetId", EntityKind.ASSET), ("assetUrl", EntityKind.ASSET_URL)):
                identifier = _schema_identifier(role, _value_at(asset, (field, "$value")), ("html5Asset", field))
                asset_parents = {"creative": reference}
                if role == EntityKind.ASSET_URL:
                    asset_parents.update(_asset_url_parents(identifier, _value_at(row, ("advertiserId", "$value"))))
                facts.append(IdentityFact(EntityRef(role, identifier), {"field": field}, asset_parents))
    return tuple(facts)


def _observed_facts(operation: CapturedOperation) -> tuple[IdentityFact, ...]:
    if operation.fault:
        return ()
    reply = decode_body(operation.service, operation.operation, operation.response_body, response=True)
    kind = _entity_kind(operation.service, operation.operation)
    if kind in (EntityKind.USER, EntityKind.NETWORK) and operation.operation in ("getCurrentUser", "getCurrentNetwork"):
        return (IdentityFact(_wire_reference(kind, _result_value(reply)), {"role": f"current-{kind}"}),)
    if kind is not None and operation.operation.startswith("create"):
        request = decode_body(operation.service, operation.operation, operation.request_body)
        return _creation_facts(kind, request, reply)
    return ()


def _preflight_identities(
    prepared: Sequence[tuple[CapturedOperation, tuple[object, ...]]], identities: ReplayIdentities
) -> None:
    build_correspondence(identities.observed, identities.replayed)
    known = set(_inventory(identities.observed, "observed"))
    for operation, args in prepared:
        for reference in _request_references(operation, args):
            identifier = _reference_identifier(reference, _value_at(args, reference.path))
            source = EntityRef(reference.kind, identifier)
            if source not in known:
                raise CorrespondenceError("unresolved typed reference", reference.path, source, ABSENT)
        known.update(fact.reference for fact in _observed_facts(operation))


def _identity_update(
    operation: CapturedOperation,
    args: tuple[object, ...],
    outcome: object,
    observed: list[IdentityFact],
    replayed: list[IdentityFact],
    correspondence: IdentityCorrespondence,
) -> IdentityCorrespondence:
    source = _observed_facts(operation)
    if not source or isinstance(outcome, GoogleAdsServerFault):
        return correspondence
    actual: tuple[IdentityFact, ...]
    kind = source[0].reference.kind
    if kind in (EntityKind.USER, EntityKind.NETWORK):
        from tests.helpers.gam_contract import record

        # The target's own long ID identifies the singleton. Its other account
        # and network fields remain in the original outcome for the wire comparison.
        identifier = _schema_identifier(kind, record(outcome).get("id", ABSENT), ("id",))
        actual = (IdentityFact(EntityRef(kind, identifier), {"role": f"current-{kind}"}),)
        if source[0].reference in correspondence.forward:
            expected = correspondence.forward[source[0].reference]
            if actual[0].reference != expected:
                raise CorrespondenceError(f"current-{kind} reference differs", (), expected, actual[0].reference)
            return correspondence
    else:
        actual_reply = render_outcome(operation.service, operation.operation, outcome)
        body = validate_request(operation.service, operation.operation, args, {})
        actual_request = decode_body(operation.service, operation.operation, etree.tostring(body))
        actual = _creation_facts(source[0].reference.kind, actual_request, actual_reply)
    observed.extend(source)
    replayed.extend(actual)
    return build_correspondence(observed, replayed)


def replay_trace(
    operations: Sequence[CapturedOperation],
    target: GamContract,
    *,
    identities: ReplayIdentities | None = None,
    before_call: Callable[[CapturedOperation], None] | None = None,
) -> ReplayTrace:
    """Replay through target.call; observed replies never supply its answers.

    Preflight is not a transaction or domain dry run. Nonvendor runtime failures
    propagate. An independently raised vendor fault is retained and later calls
    still execute, so parity can compare both actual outcomes without synthesis.
    """
    return replay_prepared(_prepare_trace(operations), target, identities=identities, before_call=before_call)


type PreparedOperation = tuple[CapturedOperation, tuple[object, ...]]


def prepare_history(windows: Sequence[Sequence[CapturedOperation]]) -> list[PreparedOperation]:
    """Preflight each sealed writer separately before ordering native POSTs across writers."""
    prepared = [pair for window in windows if window for pair in _prepare_trace(window)]
    for operation, _ in prepared:
        if operation.request_epoch_ns is None or operation.response_epoch_ns is None:
            raise ValueError(f"{operation.service}.{operation.operation} lacks its native HTTP interval")
    prepared.sort(key=lambda pair: pair[0].request_epoch_ns or 0)
    previous_end = -1
    for operation, _ in prepared:
        start, end = operation.request_epoch_ns, operation.response_epoch_ns
        if start is None or end is None or not previous_end < start <= end:
            raise ValueError(
                f"overlapping or unordered native HTTP intervals at {operation.service}.{operation.operation}"
            )
        previous_end = end
    return prepared


def replay_prepared(
    prepared: Sequence[PreparedOperation],
    target: GamContract,
    *,
    identities: ReplayIdentities | None = None,
    before_call: Callable[[CapturedOperation], None] | None = None,
) -> ReplayTrace:
    """Apply one preflighted history to one independent stand-in and identity map."""
    if target.live:
        raise ValueError("replay requires a nonlive stand-in target")
    correspondence = None
    observed: list[IdentityFact] = []
    replayed: list[IdentityFact] = []
    if identities is not None:
        _preflight_identities(prepared, identities)
        observed, replayed = list(identities.observed), list(identities.replayed)
        correspondence = build_correspondence(observed, replayed)
    event_start = len(target.events)
    outcomes: list[object] = []
    for operation, args in prepared:
        if correspondence is not None:
            rewritten = rewrite_references(args, _request_references(operation, args), correspondence)
            assert isinstance(rewritten, tuple)
            args = rewritten
        if before_call is not None:
            before_call(operation)
        try:
            outcome = target.call(operation.service, operation.operation, *args)
        except GoogleAdsServerFault as fault:
            outcome = fault
        outcomes.append(outcome)
        if correspondence is not None:
            correspondence = _identity_update(operation, args, outcome, observed, replayed, correspondence)
    return ReplayTrace(event_start, tuple(outcomes), correspondence)
