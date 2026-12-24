"""The route-conflict hook reports two rules that match the same URLs with overlapping methods.

``.pre-commit-hooks/check_route_conflicts.py`` runs over the admin app, where no pair
conflicts, so its conflict branch never runs there. These cases hand the hook a
two-rule app instead, so the detection is seen to fire — and grade its entry point's
exit codes and load-error behavior, which the admin app alone cannot exercise.
"""

import pytest
from flask import Flask

from scripts.admin_routes import iter_admin_routes
from tests.helpers.admin_session import scratch_route_app
from tests.unit._architecture_helpers import load_hook_module


def _app(*rules: tuple[str, str, list[str]]) -> Flask:
    """A Flask app registering *rules* as ``(path, endpoint, methods)``, each served by one fixed view."""
    return scratch_route_app(*((path, endpoint, lambda **_: "", methods) for path, endpoint, methods in rules))


def _conflicts(*rules: tuple[str, str, list[str]]) -> list[tuple[str, str, tuple[str, ...]]]:
    """``(first endpoint, second endpoint, overlapping methods)`` of each conflict among *rules*."""
    hook = load_hook_module("check_route_conflicts")
    return [
        (c.first.endpoint, c.second.endpoint, c.overlap) for c in hook.route_conflicts(iter_admin_routes(_app(*rules)))
    ]


def test_methods_that_do_not_overlap_on_one_path_are_no_conflict() -> None:
    assert _conflicts(("/thing", "read", ["GET"]), ("/thing", "write", ["POST"])) == []


def test_two_views_for_one_path_and_method_conflict() -> None:
    assert _conflicts(("/thing", "first", ["GET"]), ("/thing", "second", ["GET", "POST"])) == [
        ("first", "second", ("GET",))
    ]


def test_rules_that_differ_only_in_a_variable_name_conflict() -> None:
    """Both rules match every URL under ``/files/``, so only the first one ever serves."""
    assert _conflicts(("/files/<path:filename>", "first", ["GET"]), ("/files/<path:path>", "second", ["GET"])) == [
        ("first", "second", ("GET",))
    ]


def test_the_hook_reports_conflicts_and_clean_apps_by_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``check_route_conflicts()`` exits 1 naming the conflict and 0 on a clean app."""
    hook = load_hook_module("check_route_conflicts")
    conflicting = _app(("/thing", "first", ["GET"]), ("/thing", "second", ["GET"]))
    clean = _app(("/thing", "read", ["GET"]), ("/other", "write", ["POST"]))

    monkeypatch.setattr(hook, "create_app", lambda: conflicting)
    assert hook.check_route_conflicts() == 1
    assert "first" in capsys.readouterr().out

    monkeypatch.setattr(hook, "create_app", lambda: clean)
    assert hook.check_route_conflicts() == 0
    assert "No route conflicts detected" in capsys.readouterr().out


def test_a_load_error_fails_the_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``create_app`` failure propagates instead of the hook reporting success."""

    def explode() -> Flask:
        raise RuntimeError("app failed to load")

    hook = load_hook_module("check_route_conflicts")
    monkeypatch.setattr(hook, "create_app", explode)
    with pytest.raises(RuntimeError):
        hook.check_route_conflicts()
