"""Original buyer request coordinates, captured before creative grouping or upload."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.core.schemas import AdCPPackageUpdate, PackageRequest


def package_creative_sources(
    packages: Sequence[PackageRequest | AdCPPackageUpdate | Mapping[str, Any]],
) -> dict[tuple[int, str], tuple[str, ...]]:
    """Every actual occurrence of each creative on its original request package.

    This reads validated DTOs without changing assignment weights or routing. Capture it
    before an upload merges IDs into creative_ids; synthesized IDs are not buyer paths.
    """
    sources: dict[tuple[int, str], list[str]] = {}
    for package_index, package in enumerate(packages):
        for member in ("creative_ids", "creative_assignments", "creatives"):
            values = package.get(member) if isinstance(package, Mapping) else getattr(package, member)
            for index, value in enumerate(values or ()):
                creative_id = (
                    value
                    if member == "creative_ids"
                    else (value["creative_id"] if isinstance(value, Mapping) else value.creative_id)
                )
                path = f"packages[{package_index}].{member}[{index}]"
                if member != "creative_ids":
                    path += ".creative_id"
                sources.setdefault((package_index, creative_id), []).append(path)
    return {key: tuple(paths) for key, paths in sources.items()}
