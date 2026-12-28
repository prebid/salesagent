"""BDD binding for the locally-added feature on a tenant whose ad server no adapter serves.

Grades that create_media_buy refuses such a tenant with CONFIGURATION_ERROR instead of
booking the buy on the mock adapter, for each registry key of the adapters removed by
#2523. Graded on a2a, mcp, rest and e2e_rest through the ``uc002-live-ad-server`` route in
``tests/bdd/conftest.py``; every step is a shared one.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc002-unregistered-ad-server.feature")
