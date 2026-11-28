"""The routes a Flask admin application serves, read from the URL map of the app it is given.

The route-conflict hook (``.pre-commit-hooks/check_route_conflicts.py``), the route reference
(``scripts/generate_admin_route_reference.py``) and the tenant-scoping guard
(``tests/unit/test_architecture_admin_tenant_scoping.py``) all read the routes here, so they
describe the same application. Each builds the app for its own context: the hook and the
generator's command line build it in their own process, and a test passes the in-process
composition, ``admin_test_app()``. A caller puts the repository root on ``sys.path`` before
importing this module.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from flask import Flask


class AdminRoute(NamedTuple):
    path: str
    methods: tuple[str, ...]
    endpoint: str
    view: Callable[..., Any]
    arguments: frozenset[str]


def iter_admin_routes(app: Flask) -> Iterator[AdminRoute]:
    """Every URL rule of *app*, with its methods sorted and the names of its URL variables.

    ``HEAD`` and ``OPTIONS`` are left out: Flask adds them to every rule on its own.
    """
    for rule in app.url_map.iter_rules():
        methods = tuple(sorted((rule.methods or set()) - {"HEAD", "OPTIONS"}))
        yield AdminRoute(
            str(rule), methods, rule.endpoint, app.view_functions[rule.endpoint], frozenset(rule.arguments)
        )
