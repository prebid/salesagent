"""BDD binding for the locally-added task-history write-only feature (#2688).

Grades that get_task_status with include_history true returns the stored request and
response without the buyer's webhook token or authentication.credentials, on a2a, mcp,
rest and e2e_rest. Step definitions are in tests/bdd/steps/domain/uc002_task_query.py.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc002-task-history-write-only.feature")
