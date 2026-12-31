"""Verify the installed runner against the seller and the independent grading bundle."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import adcp
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDK_PACKAGE_JSON = Path(__file__).parent / "runner" / "node_modules" / "@adcp" / "sdk" / "package.json"

sys.path.insert(0, str(_REPO_ROOT))

from scripts.audit import storyboard_spec  # noqa: E402


def test_runner_sdk_targets_the_pinned_adcp_version() -> None:
    """Keep the two SDK clients aligned and grade patches within their protocol line."""
    if not _SDK_PACKAGE_JSON.is_file():
        pytest.fail(
            f"conformance runner SDK not installed at {_SDK_PACKAGE_JSON}. "
            "Run `npm ci` in tests/storyboard/runner/ — this guard asserts on the "
            "INSTALLED package deliberately, so a missing install is a real failure "
            "and not something to skip past."
        )

    sdk = json.loads(_SDK_PACKAGE_JSON.read_text(encoding="utf-8"))
    sdk_targets = sdk.get("adcp_version")
    seller = adcp.get_adcp_spec_version()
    grading = storyboard_spec.pinned_version(_REPO_ROOT)
    _assert_compatible_targets(sdk_targets, seller, grading)


def _assert_compatible_targets(runner: str, seller: str, grading: str) -> None:
    for target in (runner, seller, grading):
        assert isinstance(target, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", target), (
            f"Invalid AdCP target {target!r}"
        )
    assert len({target.rsplit(".", 1)[0] for target in (runner, seller, grading)}) == 1, (
        f"Runner targets AdCP {runner}, seller SDK {seller}, grading {grading}. "
        "Review protocol compatibility before mixing major.minor lines."
    )


def test_runner_allows_independent_patch_releases_only() -> None:
    _assert_compatible_targets("3.2.10", "3.2.7", "3.2.14")
    for runner, seller, grading in [
        ("3.3.0", "3.2.7", "3.2.14"),
        ("3.2.10", "4.2.7", "3.2.14"),
        ("3.2.10", "3.2.7", "3.3.0"),
        ("3.2", "3.2.7", "3.2.14"),
    ]:
        with pytest.raises(AssertionError):
            _assert_compatible_targets(runner, seller, grading)


def test_runner_supports_a2a_signing_dispatch() -> None:
    """A runner without A2A dispatch cannot grade the signed_requests vectors."""
    signing = _SDK_PACKAGE_JSON.parent / "dist/lib/testing/storyboard/request-signing"
    for module in ("a2a-dispatch.js", "a2a-operation-resolution.js"):
        assert (signing / module).is_file(), f"Missing {module} in {signing}"
