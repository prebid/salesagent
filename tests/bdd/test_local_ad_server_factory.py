"""BDD binding for local-ad-server-factory: one factory builds every adapter from the tenant's record (#2523)."""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-ad-server-factory.feature")
