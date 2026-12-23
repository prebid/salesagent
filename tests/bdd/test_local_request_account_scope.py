"""BDD binding for local-request-account-scope: a request reaches only the buys of the account it names (#2523)."""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-request-account-scope.feature")
