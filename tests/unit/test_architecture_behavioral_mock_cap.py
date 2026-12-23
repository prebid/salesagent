# pylint: disable=duplicate-code
"""Structural guard: hand-rolled mock constructions in behavioral tests must shrink toward the harness.

Behavioral test suites (``test_*_behavioral.py``) should drive production through
the test harness environments (``tests/harness/``), which patch external
dependencies via ``EXTERNAL_PATCHES`` and expose fluent setup helpers
(``env.set_media_buy(...)``, ``env.setup_media_buy_data()``, factory-boy rows).
Hand-rolled ``MagicMock()`` / ``Mock()`` / ``AsyncMock()`` / ``patch(...)``
constructions are the anti-pattern the harness replaces — the kind of bespoke
mock scaffolding (e.g. the former ``standard_mocks`` fixture and ``_PatchContext``
helper) that the media-buy behavioral migration removed.

This guard pins each behavioral file at its current count of mock constructions
via a per-file cap dict that can only shrink (same ratcheting convention as
``test_architecture_no_value_error_in_impl`` and ``.duplication-baseline``).
New behavioral files with mock constructions fail immediately; existing files
that drop below their cap force it down (no silent regression). The intent is to
keep the harness migration's gains and steer remaining mocks toward env fluent
helpers — e.g. ``MediaBuyUpdateEnv.set_media_buy`` / ``set_currency_limit``
instead of locally built mock MediaBuy / CurrencyLimit objects.

Only ``test_*_behavioral.py`` files are scanned; other test files legitimately
construct mocks and are out of scope here.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.unit._architecture_helpers import iter_call_expressions, rel

# Per-file cap on hand-rolled mock constructions in behavioral test files.
# Frozen at the current count; can only shrink. New behavioral files with mock
# constructions fail immediately (force a deliberate cap entry or harness use).
BEHAVIORAL_MOCK_CONSTRUCTION_CAP: dict[str, int] = {
    # 27 -> 26: test_creative_in_valid_state_assigned_successfully deleted. It graded
    # ``validate_creative_format_against_product`` directly -- said so in its own docstring
    # -- and that helper is gone, replaced by the one satisfaction function
    # (src/core/format_satisfaction.py). Its product was a bare ``MagicMock()``, which
    # answers every unstubbed attribute with a truthy child, so it graded the mock.
    # 26 -> 20: the six tests of ``_validate_and_convert_format_ids`` deleted with it. No
    # production path called it; the package format selector gate refuses those references.
    "tests/integration/test_create_media_buy_behavioral.py": 17,
    "tests/integration/test_delivery_poll_behavioral.py": 2,
    "tests/integration/test_delivery_webhook_behavioral.py": 0,
    # 44 -> 40: TestAdapterSupportAnnotation deleted (it graded a field no model declares).
    # 39 -> 38: test_zero_format_ids_raises_value_error (deleted by #2474: format_ids alone is
    # legal under the 3.2 anyOf) and test_zero_properties_raises_value_error (deleted by #2330:
    # conversion takes the resolved selectors and no longer refuses an empty list) both gone.
    "tests/integration/test_get_products_behavioral.py": 33,
    # 17 -> 13: the filter, sort and advisory tests deleted with their registry-only
    # ``_call_impl`` helper. They are graded by BR-UC-005 scenarios on four transports or
    # by their CreativeFormatsEnv twins in tests/integration/ (the file's docstring maps each).
    # 13 -> 1: the referral-capability policy reads the constant instead of a mocked
    # registry's response, the referral-warning test is deleted, and the registry-failure
    # test keeps only the patch that injects its fault.
    "tests/unit/test_creative_formats_behavioral.py": 1,
    "tests/unit/test_delivery_poll_behavioral.py": 1,
    # 2 -> 1: the webhook delivery path owns its connection and the retry-loop
    # test builds a real QueuedWebhook instead of mocking a config object.
    "tests/unit/test_delivery_service_behavioral.py": 1,
    # 103 -> 88: fifteen hand-rolled ``MagicMock()`` package rows replaced by
    # ``stub_package_row``, which derives the attribute set from
    # ``MediaPackage.__table__.columns`` instead of setting the two attributes each site
    # happened to need.
    # 64 -> 5: the unit tests that served a buy's packages through mocks were deleted
    # (#2523); BR-UC-003 scenarios grade their claims on the wire.
    # 5 -> 1: the two helpers only those tests used (``_make_mock_currency_limit``,
    # ``_setup_creative_mocks``) deleted with them.
    "tests/unit/test_update_media_buy_behavioral.py": 1,
}

# unittest.mock construction callables counted as hand-rolled mocking.
_MOCK_CALLABLES = frozenset({"MagicMock", "Mock", "AsyncMock", "NonCallableMock", "PropertyMock", "patch"})


def _is_behavioral_test_file(path: Path) -> bool:
    name = path.name
    return name.startswith("test_") and name.endswith("_behavioral.py")


def _count_mock_constructions(filepath: Path) -> list[int]:
    """Return line numbers of hand-rolled mock constructions in a behavioral test file.

    Counts direct (``MagicMock(...)``) and attribute (``mock.patch(...)``) call
    shapes for the unittest.mock construction callables. Non-behavioral files
    return ``[]`` (out of scope). ``env.mock[...]`` accesses are not calls to a
    mock constructor and are not counted.
    """
    if not _is_behavioral_test_file(filepath):
        return []
    try:
        tree = ast.parse(filepath.read_text(encoding="utf-8"), filename=str(filepath))
    except (OSError, SyntaxError):
        return []
    lines: list[int] = []
    for node in iter_call_expressions(tree):
        func = node.func
        if isinstance(func, ast.Name) and func.id in _MOCK_CALLABLES:
            lines.append(node.lineno)
        elif isinstance(func, ast.Attribute) and func.attr in _MOCK_CALLABLES:
            lines.append(node.lineno)
    return lines


_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCAN_DIRS = [_REPO_ROOT / "tests"]


def _rel(path: Path) -> str:
    return rel(path, _REPO_ROOT).replace("\\", "/")


from tests.unit._per_file_cap_guard import (
    assert_capped_files_still_exist,
    assert_caps_only_shrink,
    assert_per_file_caps,
)


def test_behavioral_mock_constructions_within_caps() -> None:
    """Behavioral test files must not exceed their hand-rolled mock cap; new files fail."""
    assert_per_file_caps(
        cap_dict=BEHAVIORAL_MOCK_CONSTRUCTION_CAP,
        count_sites=_count_mock_constructions,
        scan_dirs=_SCAN_DIRS,
        site_label="hand-rolled mock construction",
        typed_raise_hint="drive production through a tests/harness/ env (EXTERNAL_PATCHES + fluent setup helpers) instead",
        rel=_rel,
    )


def test_behavioral_mock_capped_files_still_exist() -> None:
    """Stale-cap detection — every capped file path must still exist on disk."""
    assert_capped_files_still_exist(
        BEHAVIORAL_MOCK_CONSTRUCTION_CAP,
        "BEHAVIORAL_MOCK_CONSTRUCTION_CAP",
        repo_root=_REPO_ROOT,
    )


def test_behavioral_mock_caps_only_shrink() -> None:
    """If a behavioral file has fewer mock constructions than its cap, lower the cap to match."""
    assert_caps_only_shrink(
        BEHAVIORAL_MOCK_CONSTRUCTION_CAP,
        _count_mock_constructions,
        repo_root=_REPO_ROOT,
    )
