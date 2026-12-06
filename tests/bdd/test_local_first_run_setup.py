"""Bind this seller's local first-run deployment contract (#2260)."""

import pytest
from pytest_bdd import scenarios

# These cases boot Alembic and the real serving process with a cold SDK import.
# Allow the 180s readiness probe, database setup and child-process teardown.
pytestmark = pytest.mark.timeout(300)

scenarios("features/local-first-run-setup.feature")
