"""BDD scenario binding for UC-010: Discover Seller Capabilities.

Uses pytest-bdd's ``scenarios()`` to auto-generate test functions
from the compiled feature file. Step definitions are imported via conftest.py.

Wiring is gated per tag (#1592):
- Wired tags run for real via the wired-tags gate in conftest
  ``_harness_env``; scenarios failing on production gaps carry explicit
  ``_XFAIL_TAGS`` / ``_SELECTIVE_XFAIL`` entries.
- Tags not yet wired xfail fast at the gate; unbound steps auto-xfail via
  the ``StepDefinitionNotFoundError`` hook.
"""

from __future__ import annotations

import os
from dataclasses import replace
from urllib.parse import urlsplit

import pytest
from pytest_bdd import scenarios

from tests.harness.transport import E2EConfig
from tests.helpers.marker_names import derive_marker_names


@pytest.fixture
def e2e_stack(request: pytest.FixtureRequest, e2e_stack: E2EConfig | None) -> E2EConfig | None:
    """Only the storyboard server runs the controller. Its DB is the shared stack's,
    even when the other scenarios use per-worker servers and databases.
    """
    if "T-UC-010-v31-compliance-testing" not in derive_marker_names(request.node):
        return e2e_stack

    shared = E2EConfig.from_environment(per_worker=False)
    if shared is None:
        return None
    origin = os.environ.get("E2E_STORYBOARD_BASE_URL", "http://adcp-server-storyboard:8080")
    return replace(shared, base_url=origin, server_host=urlsplit(origin).hostname, tls_base_url=None)


scenarios("features/BR-UC-010-discover-seller-capabilities.feature")
