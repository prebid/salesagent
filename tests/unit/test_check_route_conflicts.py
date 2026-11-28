"""The route-conflict hook reports two rules that match the same URLs with overlapping methods.

``.pre-commit-hooks/check_route_conflicts.py`` runs over the admin app, where no pair
conflicts, so its conflict branch never runs there. These cases hand ``route_conflicts`` a
two-rule app instead, so the detection is seen to fire.
"""

from flask import Flask

from scripts.admin_routes import iter_admin_routes
from tests.unit._architecture_helpers import load_hook_module


def _conflicts(*rules: tuple[str, str, list[str]]) -> list[tuple[str, str, tuple[str, ...]]]:
    """``(first endpoint, second endpoint, overlapping methods)`` of each conflict among *rules*."""
    app = Flask(__name__, static_folder=None)
    for path, endpoint, methods in rules:
        app.add_url_rule(path, endpoint, lambda **_: "", methods=methods)
    hook = load_hook_module("check_route_conflicts")
    return [(c.first.endpoint, c.second.endpoint, c.overlap) for c in hook.route_conflicts(iter_admin_routes(app))]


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
