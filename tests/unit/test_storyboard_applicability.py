"""The audit judges the same seller and the same gates with and without the bundle."""

import json

import pytest

from scripts.audit import storyboard_check_index as checks
from scripts.audit import storyboard_coverage_map as coverage
from scripts.audit import storyboard_roadmap as roadmap
from scripts.audit import storyboard_spec as spec
from tests.unit._storyboard_guard_env import ADCP_HOME, REPO_ROOT, requires_pinned_bundle

REL = "universal/example.yaml"
PHASE = "phases:\n  - id: discover\n"
REPLAY = """caller:
  role: compliance_runner
phases:
  - id: deliver
    steps:
      - id: retry
        task: replay_webhook_vector
"""


@pytest.mark.parametrize(
    ("gate", "expected", "detail"),
    [
        ("path: media_buy.features.inline_creative_management, equals: true", "ON-PATH", "true"),
        ("path: media_buy.propagation_surfaces, contains: snapshot", "ON-PATH", "snapshot"),
        ("path: media_buy.buying_modes, contains: wholesale", "OFF-PATH", "brief"),
        ("path: media_buy.buying_modes, not_contains: wholesale", "ON-PATH", "brief"),
        ("path: media_buy.features.catalog_management, present: true", "ON-PATH", "false"),
        ('path: media_buy.features.inline_creative_management, equals: "true"', "OFF-PATH", "declared true"),
        ("path: creative.modes, not_contains: library", "OFF-PATH", "absent"),
        ("path: media_buy.portfolio.publisher_domains, present: true", "GATED", "unresolved"),
        ("path: creative, present: true", "OFF-PATH", "absent"),
        ("path: creative, present: false", "ON-PATH", "absent"),
        ("path: future_protocol.mode, equals: true", "GATED", "future_protocol.mode"),
    ],
)
def test_capability_predicates(gate: str, expected: str, detail: str) -> None:
    text = f"requires_capability: {{{gate}}}\n" + PHASE
    status, reason = coverage.classify(REL, text, {}, set())
    assert status == expected
    assert detail in reason
    if expected == "OFF-PATH":
        assert "not_applicable" in reason


def test_known_false_beats_unknown_and_a_missing_tool_beats_a_true_predicate() -> None:
    gates = """requires_all_capabilities:
  - {path: media_buy.propagation_surfaces, contains: snapshot}
  - {path: future_protocol.mode, equals: true}
"""
    assert coverage.classify(REL, gates + PHASE, {}, set())[0] == "GATED"
    text = gates + "  - {path: creative.has_creative_library, equals: true}\n" + PHASE
    status, reason = coverage.classify(REL, text, {}, set())
    assert status == "OFF-PATH"
    assert "creative.has_creative_library" in reason and "absent" in reason
    tools = "required_tools:\n  - unavailable\n"
    gate = "requires_capability: {path: media_buy.buying_modes, contains: brief}\n"
    assert coverage.classify(REL, tools + gate + PHASE, {}, set())[0] == "OFF-PATH"


def test_only_receiver_replays_without_seller_checks_are_excluded() -> None:
    status, reason = coverage.classify(REL, REPLAY, {}, set())
    assert status == "OFF-PATH" and "buyer" in reason
    for seller in (
        REPLAY.replace("compliance_runner", "buyer_agent"),
        REPLAY.replace("replay_webhook_vector", "get_products"),
        REPLAY + "        validations:\n          - check: field_present\n",
        REPLAY + "      - id: receipt\n        task: expect_webhook\n",
    ):
        assert coverage.classify(REL, seller, {}, set())[0] == "ON-PATH"


def test_vendored_index_applies_the_same_seller_rules() -> None:
    snapshot = json.loads((REPO_ROOT / "tests/fixtures/adcp_storyboards_pinned/index.json").read_text())
    statuses = coverage.statuses_from_vendored_index(REPO_ROOT, snapshot)
    on_path = [rel for rel, status in statuses.items() if status == "ON-PATH"]
    assert roadmap.check_issue_map_complete(REPO_ROOT, on_path) == []
    scenarios = "protocols/media-buy/scenarios/"
    assert statuses["universal/webhook-receiver-envelope.yaml"] == "OFF-PATH"
    assert statuses[scenarios + "inline_creatives_without_sync.yaml"] == "ON-PATH"
    assert statuses[scenarios + "dependency_impairment_audience.yaml"] == "ON-PATH"
    assert statuses[scenarios + "dependency_impairment_cardinality.yaml"] == "OFF-PATH"


@requires_pinned_bundle
def test_vendored_statuses_match_every_pinned_storyboard() -> None:
    snapshot = json.loads((REPO_ROOT / "tests/fixtures/adcp_storyboards_pinned/index.json").read_text())
    dist = spec.dist_root(ADCP_HOME, spec.pinned_version(REPO_ROOT))
    owners = spec.requiring_indexes(dist)
    decl = spec.declared_capabilities(REPO_ROOT)
    expected = {
        sb.rel: coverage.classify(sb.rel, sb.text, decl, coverage.ADVERTISED_TOOLS, owners)[0]
        for sb in spec.storyboards(dist)
    }
    assert coverage.statuses_from_vendored_index(REPO_ROOT, snapshot) == expected


@requires_pinned_bundle
def test_coverage_and_index_agree_on_the_full_seller_surface() -> None:
    snapshot = json.loads((REPO_ROOT / "tests/fixtures/adcp_storyboards_pinned/index.json").read_text())
    statuses = coverage.statuses_from_vendored_index(REPO_ROOT, snapshot)
    records = checks.build(REPO_ROOT, ADCP_HOME)["records"]
    assert {r["storyboard"] for r in records if r["gate"] == "ON-PATH"} == {
        rel for rel, status in statuses.items() if status == "ON-PATH"
    }
    for record in records:
        entry = snapshot["storyboards"][record["storyboard"]]
        declares = "requires_capability" in entry or "requires_all_capabilities" in entry
        if record["gate"] == "GATED":
            assert declares
        if declares:
            assert record["gate_reason"]
            if record["gate"] == "ON-PATH":
                assert "declared" in record["gate_reason"]
