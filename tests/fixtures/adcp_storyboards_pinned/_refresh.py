#!/usr/bin/env python3
"""Refresh the offline storyboard index from the release in .storyboard-version.

Set ADCP_HOME to the extracted release root or a local adcp clone and run
    uv run python tests/fixtures/adcp_storyboards_pinned/_refresh.py

The SDK's vendored production schemas and signing vectors move separately.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))

from scripts.audit import storyboard_spec  # noqa: E402

ADCP = storyboard_spec.adcp_home(REPO_ROOT)
OUT = Path(__file__).parent / "index.json"


def build() -> dict[str, object]:
    version = storyboard_spec.pinned_version(REPO_ROOT)
    dist = storyboard_spec.dist_root(ADCP, version)
    if not dist.is_dir():
        raise SystemExit(f"pinned compliance tree not found: {dist}\nIs ~/projects/adcp cloned and current?")

    required_by = storyboard_spec.requiring_indexes(dist)

    storyboards: dict[str, dict[str, object]] = {}
    for sb in storyboard_spec.storyboards(dist):
        entry: dict[str, object] = {"phases": sorted(storyboard_spec.phases(sb.text))}
        if storyboard_spec.buyer_receiver_only(sb.text):
            entry["buyer_receiver_only"] = True
        if capability := storyboard_spec.requires_capability(sb.text):
            # Keyed by the MATCHER the storyboard declared. Writing "equals"
            # unconditionally is what made the index a third copy of the
            # equals-only assumption: 28 of 54 declaring storyboards use
            # `contains` or `present` and were transcribed as ungated.
            path, matcher, value = capability
            entry["requires_capability"] = {"path": path, matcher: value}
        if gates := storyboard_spec.requires_all_capabilities(sb.text):
            entry["requires_all_capabilities"] = [{"path": path, matcher: value} for path, matcher, value in gates]
        if tools := storyboard_spec.required_tools(sb.text):
            entry["required_tools"] = sorted(tools)
        if owners := required_by.get(sb.stem):
            entry["required_by"] = sorted(owners)
        tier = storyboard_spec.storyboard_tier(sb.rel)
        if tier == "specialisms":
            entry["specialism"] = sb.rel.split("/")[1]
        elif tier == "protocols":
            entry["protocol"] = sb.rel.split("/")[1]
        elif tier == "universal":
            entry["universal"] = True
        storyboards[sb.rel] = entry

    return {
        "adcp_spec_version": version,
        "source": f"adcontextprotocol/adcp dist/compliance/{version}",
        "storyboard_count": len(storyboards),
        "storyboards": storyboards,
    }


if __name__ == "__main__":
    index = build()
    OUT.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"wrote {OUT.relative_to(REPO_ROOT).as_posix()} — {index['storyboard_count']} storyboards at {index['adcp_spec_version']}"
    )
