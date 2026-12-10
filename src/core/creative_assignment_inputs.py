"""Detached library and inline assignment inputs shared by requests and storage."""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from typing import TYPE_CHECKING, NamedTuple

from adcp.types import CreativeAssignment as LibraryCreativeAssignment

from src.core.creative_sources import package_creative_sources
from src.core.errors.details import ValidationDetails
from src.core.exceptions import AdCPValidationError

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
    from src.core.validation_helpers import refuse_unsupported_assignment_terms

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
        terms = PackageCreativeInputs(tuple(groups[0].values()), tuple(groups[1].values()))
        refuse_unsupported_assignment_terms(
            terms.library + terms.inline, source_fields=sources, package_index=package_index
        )
        result.append(terms)
    return tuple(result)
