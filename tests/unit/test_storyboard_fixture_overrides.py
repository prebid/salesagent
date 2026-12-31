"""Check what the runner actually grades against the published compliance bundle."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from tests.storyboard import test_storyboard_conformance as suite
from tests.unit._storyboard_guard_env import DIST, requires_pinned_bundle

_SIGNING = Path("test-vectors/request-signing")
_STUBS = {
    "profile-3.2/positive/001-post-with-content-digest.json",
    "profile-3.2/negative/001-base64url-sf-binary.json",
}


@pytest.fixture
def graded(tmp_path, monkeypatch):
    assert DIST is not None
    source = tmp_path / "published" / "compliance"
    shutil.copytree(DIST, source)
    monkeypatch.setattr(suite, "_bundle_path", lambda _: str(source))
    return Path(suite._graded_compliance_dir())


@requires_pinned_bundle
def test_webhook_uses_only_published_discovery(graded):
    path = Path("universal/webhook-emission.yaml")
    assert (graded / path).read_bytes() == (DIST / path).read_bytes()
    board = yaml.safe_load((graded / path).read_text())
    phase = next(phase for phase in board["phases"] if phase["id"] == "capability_discovery")
    (discover,) = (step for step in phase["steps"] if step.get("task") == "get_products")
    assert {"product_id", "pricing_option_id"} <= {output["key"] for output in discover["context_outputs"]}


@requires_pinned_bundle
def test_only_incomplete_signing_requests_change(graded):
    from src.core.schemas import CreateMediaBuyRequest

    original = DIST / _SIGNING
    actual = graded / _SIGNING
    changed = {
        path.relative_to(original).as_posix()
        for path in original.rglob("*")
        if path.is_file() and path.read_bytes() != (actual / path.relative_to(original)).read_bytes()
    }
    assert changed == _STUBS
    for name in changed:
        before = json.loads((original / name).read_text())
        after = json.loads((actual / name).read_text())
        stub = json.loads(before["request"].pop("body"))
        body = json.loads(after["request"].pop("body"))
        assert before == after
        assert stub == {"plan_id": body["plan_id"]}
        CreateMediaBuyRequest.model_validate(body)


def test_completed_probe_is_preserved_even_under_the_old_name():
    from tests.storyboard.corrected_vectors import correct_vector_text

    request = {"url": "https://seller.example/adcp/create_media_buy", "body": '{"plan_id":"plan_001","packages":[]}'}
    source = json.dumps({"request": request}, indent=2)
    assert correct_vector_text("positive/002-post-with-content-digest", source) == source
