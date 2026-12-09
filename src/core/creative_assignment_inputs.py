"""Detached library and inline assignment inputs shared by requests and storage."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import TYPE_CHECKING, NamedTuple

from adcp.types import CreativeAssignment as LibraryCreativeAssignment

from src.core.creative_sources import package_creative_sources
from src.core.errors.details import CapabilityRefusalDetails, ValidationDetails
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPConfigurationError, AdCPValidationError

if TYPE_CHECKING:
    from src.core.schemas import PackageRequest


class PackageCreativeInputs(NamedTuple):
    library: tuple[LibraryCreativeAssignment, ...]
    inline: tuple[LibraryCreativeAssignment, ...]


def package_creative_inputs(packages: Sequence[PackageRequest]) -> tuple[PackageCreativeInputs, ...]:
    """Detach effective terms once, retaining original package positions and ownership.

    Equal occurrences coalesce for execution; original occurrences remain in the
    caller's source map and original JSON for hashing and error coordinates.
    """
    sources = package_creative_sources(packages)
    result: list[PackageCreativeInputs] = []
    for package_index, package in enumerate(packages):
        groups: tuple[dict[str, LibraryCreativeAssignment], dict[str, LibraryCreativeAssignment]] = ({}, {})
        values = (
            [LibraryCreativeAssignment(creative_id=cid) for cid in package.creative_ids or ()]
            + list(package.creative_assignments or ()),
            package.creatives or (),
        )
        inline_bodies: dict[str, object] = {}
        for inline, items in enumerate(values):
            for item in items:
                # Adopt the SDK's declared fields, rather than maintaining another
                # field schema for inline assets and canonical assignment objects.
                term = LibraryCreativeAssignment.model_validate(
                    {
                        name: deepcopy(value)
                        for name in LibraryCreativeAssignment.model_fields
                        if (value := getattr(item, name, None)) is not None
                    }
                )
                if term.placement_refs is not None:
                    term.placement_ids = None
                existing = groups[inline].get(term.creative_id)
                conflicting_inline = inline == 1 and inline_bodies.setdefault(term.creative_id, item) != item
                if (
                    conflicting_inline
                    or term.creative_id in groups[1 - inline]
                    or (existing is not None and existing != term)
                ):
                    raise AdCPValidationError(
                        details=ValidationDetails(package_index=package_index, creative_id=term.creative_id),
                        field=sources[(package_index, term.creative_id)][-1],
                    )
                groups[inline][term.creative_id] = term
        result.append(PackageCreativeInputs(tuple(groups[0].values()), tuple(groups[1].values())))
    return tuple(result)


def assignment_placement_ids(
    assignment: LibraryCreativeAssignment,
    placements: Sequence[Mapping[str, object]] | None,
    *,
    field: str,
    id_only: bool = False,
) -> list[str] | None:
    """Resolve only within purchased inventory, retaining the caller's structured terms.

    ``id_only`` protects existing legacy update storage from flattening a publisher
    collision. The canonical writer keeps the full SDK refs instead.
    """
    from adcp.types import PlacementReference as LibraryPlacementReference

    refs = assignment.placement_refs
    member = "placement_refs" if refs is not None else "placement_ids"
    if refs is None:
        if assignment.placement_ids is None:
            return None
        refs = [LibraryPlacementReference(placement_id=pid) for pid in assignment.placement_ids]
    path = f"{field}.{member}"
    if placements is None:
        raise AdCPConfigurationError(field=path)
    if not placements:
        raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability=member), field=path)
    result = []
    for ref in refs:
        matches = [p for p in placements if p.get("placement_id") == ref.placement_id]
        scoped = [
            p for p in matches if ref.publisher_domain is None or p.get("publisher_domain") == ref.publisher_domain
        ]
        if len(scoped) != 1:
            raise AdCPValidationError(
                details=ValidationDetails(creative_id=assignment.creative_id, rejected_value=ref.placement_id),
                field=path,
            )
        if id_only and len(matches) != 1:
            raise AdCPCapabilityNotSupportedError(
                details=CapabilityRefusalDetails(capability="publisher-scoped placement routing"), field=path
            )
        result.append(ref.placement_id)
    return result
