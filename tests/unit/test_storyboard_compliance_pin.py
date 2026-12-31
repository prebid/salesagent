"""The offline snapshot, audit and live runner grade the same compliance release."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from scripts.audit import storyboard_coverage_map as coverage
from scripts.audit import storyboard_spec as spec
from tests.unit._storyboard_guard_env import ADCP_HOME, REPO_ROOT, requires_pinned_bundle

_INDEX = REPO_ROOT / "tests/fixtures/adcp_storyboards_pinned/index.json"


def test_storyboard_pin_is_independent_of_installed_sdk(tmp_path: Path) -> None:
    pin = tmp_path / ".storyboard-version"
    for release in ("3.2.98", "3.2.99"):
        pin.write_text(release + "\n")
        assert spec.pinned_version(tmp_path) == release


@pytest.mark.parametrize("value", [None, "", "3.2", "../3.2.1", "3.2.1\nother"])
def test_invalid_pin_never_falls_back_to_sdk(tmp_path: Path, value: str | None) -> None:
    if value is not None:
        (tmp_path / ".storyboard-version").write_text(value)
    with pytest.raises(spec.StoryboardAuditError, match=".storyboard-version"):
        spec.pinned_version(tmp_path)


def test_stale_release_bundle_is_rejected(tmp_path: Path) -> None:
    folder = tmp_path / "compliance"
    folder.mkdir()
    (folder / "index.json").write_text('{"adcp_version":"3.2.98"}')
    with pytest.raises(spec.StoryboardAuditError, match="3.2.99"):
        spec.dist_root(tmp_path, "3.2.99")


def test_only_storyboard_level_capability_groups_affect_coverage() -> None:
    phases = "phases:\n  - requires_all_capabilities: [{path: ignored, present: true}]\n"
    gates = """requires_all_capabilities:
  - path: media_buy.buying_modes
    contains: wholesale
  - {path: enabled, equals: true}
"""
    rel = "universal/example.yaml"
    assert coverage.classify(rel, phases, {}, set())[0] == "ON-PATH"
    status, reason = coverage.classify(rel, gates + phases, {}, set())
    assert status == "GATED"
    assert "media_buy.buying_modes contains wholesale" in reason
    assert "enabled == true" in reason
    assert "ignored" not in reason
    single = "requires_capability: {path: roles, not_contains: operator}\n"
    _, combined = coverage.classify(rel, single + gates, {}, set())
    assert "roles not_contains operator" in combined and reason in combined

    entry = {
        "requires_all_capabilities": [
            {"path": "media_buy.buying_modes", "contains": "wholesale"},
            {"path": "enabled", "equals": True},
        ]
    }
    assert coverage.statuses_from_vendored_index(REPO_ROOT, {"storyboards": {rel: entry}}) == {rel: status}


@pytest.mark.parametrize("value", ["[]", "true", "[{path: x, present: true}]", "[{path: x}, {path: y, present: true}]"])
def test_malformed_capability_groups_fail_closed(value: str) -> None:
    with pytest.raises(spec.StoryboardAuditError):
        spec.requires_all_capabilities(f"requires_all_capabilities: {value}")


def test_snapshot_matches_storyboard_version() -> None:
    assert json.loads(_INDEX.read_text())["adcp_spec_version"] == spec.pinned_version(REPO_ROOT)


def _grading_citations() -> Iterator[tuple[str, dict[str, str]]]:
    """Feature headers and ordinary scenarios can cite grading files without a storyboard tag."""
    for feature in (REPO_ROOT / "tests/bdd/features").rglob("*.feature"):
        for number, line in enumerate(feature.read_text(encoding="utf-8").splitlines(), 1):
            if "@source" not in line or "repo=adcp" not in line:
                continue
            fields = dict(re.findall(r"(\w+)=(\S+)", line))
            path = fields.get("path", "")
            if not path.startswith(("dist/compliance/", "static/compliance/source/")):
                continue
            # The seller's vendored signing vectors follow the Python SDK.
            if spec.normalize_cited_path(path).startswith("test-vectors/"):
                continue
            yield f"{feature.name}:{number}", fields


def test_all_bdd_storyboard_and_kit_citations_follow_grading() -> None:
    version = spec.pinned_version(REPO_ROOT)
    for location, fields in _grading_citations():
        assert fields.get("ref") == f"v{version}", location
        if fields["path"].startswith("dist/"):
            assert fields["path"].startswith(f"dist/compliance/{version}/"), location


@requires_pinned_bundle
def test_bdd_grading_files_and_named_steps_exist() -> None:
    assert ADCP_HOME is not None
    root = spec.dist_root(ADCP_HOME, spec.pinned_version(REPO_ROOT))
    for location, fields in _grading_citations():
        path = root / spec.normalize_cited_path(fields["path"])
        assert path.is_file(), f"{location} cites missing {path}"
        if "phase" not in fields and "step" not in fields:
            continue
        phases = yaml.safe_load(path.read_text(encoding="utf-8"))["phases"]
        if "phase" in fields:
            phases = [phase for phase in phases if phase["id"] == fields["phase"]]
            assert phases, f"{location} cites missing phase {fields['phase']}"
        if "step" in fields:
            steps = {step["id"] for phase in phases for step in phase.get("steps", [])}
            assert fields["step"] in steps, f"{location} cites missing step {fields['step']}"


@requires_pinned_bundle
def test_storyboard_bindings_follow_their_respective_releases() -> None:
    from scripts.audit import storyboard_binding_sweep as sweep

    assert ADCP_HOME is not None
    result = sweep.audit(REPO_ROOT, ADCP_HOME)
    assert result["scenario_count"] > 0
    broken = {
        row["identifier"]: row["findings"]
        for row in result["bindings"]
        if row["bucket"] in (sweep.BUCKET_WRONG_SOURCE, sweep.BUCKET_TAG_UNJUSTIFIED)
    }
    assert not broken


@requires_pinned_bundle
def test_snapshot_matches_published_storyboards() -> None:
    from tests.fixtures.adcp_storyboards_pinned import _refresh

    assert _refresh.build() == json.loads(_INDEX.read_text())


@requires_pinned_bundle
def test_grading_trusts_the_kits_public_signing_keys() -> None:
    from scripts.setup.seed_storyboard_tenant import grading_compliance_root
    from scripts.setup.storyboard_signing import GRADING_RATE_ABUSE_KEYID, counterparty_kids, grading_jwks

    kit = yaml.safe_load((grading_compliance_root() / "test-kits/signed-requests-runner.yaml").read_text())
    jwks = grading_jwks()
    trusted = set(counterparty_kids(jwks))
    assert GRADING_RATE_ABUSE_KEYID in trusted
    assert kit["functional_dispatch"]["signing_keyid"] != GRADING_RATE_ABUSE_KEYID
    assert kit["functional_dispatch"]["signing_keyid"] in trusted
    assert {entry["keyid"] for entry in kit["runner_signing_keys"]} <= trusted
    for key in jwks["keys"]:
        assert {"d", "_private_d_for_test_only", "$comment"}.isdisjoint(key)


@requires_pinned_bundle
def test_only_routable_signing_stubs_are_corrected(tmp_path: Path) -> None:
    """Protect the published vector bytes, including the unroutable multiple-trailing-dots case."""
    from src.core.tools.registry import TOOLS
    from tests.storyboard.corrected_vectors import corrected_compliance_tree

    assert ADCP_HOME is not None
    source = spec.dist_root(ADCP_HOME, spec.pinned_version(REPO_ROOT))
    vectors = Path("test-vectors/request-signing")
    original = {p.relative_to(source / vectors): p.read_bytes() for p in (source / vectors).rglob("*.json")}
    tree = corrected_compliance_tree(source, tmp_path / "graded")
    changed = set()
    for path, before in original.items():
        assert (source / vectors / path).read_bytes() == before
        after = (tree / vectors / path).read_bytes()
        if before == after:
            continue
        changed.add(path.as_posix())
        stub = json.loads(before)["request"]["body"]
        body = json.loads(after)["request"]["body"]
        assert json.loads(stub) == {"plan_id": "plan_001"}, path
        TOOLS["create_media_buy"].dto.model_validate_json(body)
        assert json.loads(body)["plan_id"] == "plan_001"
        assert after == before.replace(json.dumps(stub).encode(), json.dumps(body).encode(), 1), path
    assert changed == {
        "positive/002-post-with-content-digest.json",
        "negative/018-digest-covered-when-forbidden.json",
        "profile-3.2/positive/001-post-with-content-digest.json",
        "profile-3.2/negative/001-base64url-sf-binary.json",
    }


def test_upstream_repair_at_a_known_stub_path_survives_verbatim() -> None:
    from tests.factories import CreateMediaBuyRequestFactory
    from tests.storyboard.corrected_vectors import correct_vector_text

    body = CreateMediaBuyRequestFactory.payload(plan_id="upstream-plan")
    request = {"url": "https://seller.example.com/adcp/create_media_buy", "body": json.dumps(body)}
    source = json.dumps({"request": request}, indent=2)
    assert correct_vector_text("positive/002-post-with-content-digest", source) == source
