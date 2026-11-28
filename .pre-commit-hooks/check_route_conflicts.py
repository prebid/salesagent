#!/usr/bin/env python3
"""Pre-commit hook to detect Flask route conflicts.

This hook detects when two rules of the Flask admin app match the same URLs with an
overlapping method. Only one of the two ever serves, which can cause unpredictable
behavior and authentication issues.

Examples of conflicts:
- Two @app.route() decorators with the same path
- Blueprint routes that duplicate service-registered routes
- Two rules that differ only in a variable name, such as ``/static/<path:filename>``
  and ``/static/<path:path>``

Exit codes:
    0: No route conflicts found
    1: Route conflicts detected
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from itertools import combinations
from pathlib import Path
from typing import NamedTuple

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.admin_routes import AdminRoute, iter_admin_routes
from src.admin.app import create_app

#: A URL variable, ``<converter(arguments):name>`` or ``<name>``; group 1 is the converter.
_VARIABLE = re.compile(r"<(?:([^<>:]+):)?[^<>]+>")


class RouteConflict(NamedTuple):
    path: str  # the rule both routes share, with its variable names removed
    first: AdminRoute
    second: AdminRoute
    overlap: tuple[str, ...]


def _matched_urls(path: str) -> str:
    """*path* with each variable's name removed and its converter kept, so rules that match the same URLs agree.

    Converters are compared by name, so ``<x>`` and ``<string:x>`` still count as different
    though both match the same URLs.
    """
    return _VARIABLE.sub(lambda variable: f"<{variable.group(1) or 'default'}>", path)


def route_conflicts(routes: Iterable[AdminRoute]) -> list[RouteConflict]:
    """Each pair of *routes* that match the same URLs with an overlapping method."""
    by_urls: defaultdict[str, list[AdminRoute]] = defaultdict(list)
    for route in routes:
        by_urls[_matched_urls(route.path)].append(route)
    return [
        RouteConflict(urls, first, second, overlap)
        for urls, group in by_urls.items()
        for first, second in combinations(group, 2)
        if (overlap := tuple(sorted(set(first.methods) & set(second.methods))))
    ]


def check_route_conflicts() -> int:
    """Check the admin app's URL map for route conflicts.

    Returns:
        0 if no conflicts, 1 if conflicts found
    """
    conflicts = route_conflicts(iter_admin_routes(create_app()))
    if not conflicts:
        print("✅ No route conflicts detected")
        return 0

    print("\n❌ ROUTE CONFLICTS DETECTED:")
    print("=" * 80)
    for conflict in conflicts:
        print(f"\n🔴 Path: {conflict.path}")
        print(f"   Conflicting endpoints: {conflict.first.endpoint}, {conflict.second.endpoint}")
        print(f"   Route 1: {conflict.first.path} {list(conflict.first.methods)}")
        print(f"   Route 2: {conflict.second.path} {list(conflict.second.methods)}")
        print(f"   Overlapping methods: {list(conflict.overlap)}")

    print("\n" + "=" * 80)
    print("\n⚠️  Route conflicts can cause:")
    print("   - Unpredictable routing behavior (only one of the rules ever serves)")
    print("   - Authentication failures (wrong decorator applied)")
    print("   - 404/401 errors")
    print("\n💡 Solution:")
    print("   - Remove duplicate @app.route() or @blueprint.route() decorators")
    print("   - Ensure each path + HTTP method combination is unique")
    print("   - RESTful routes (same path, different methods) are OK")
    print()
    return 1


if __name__ == "__main__":
    sys.exit(check_route_conflicts())
