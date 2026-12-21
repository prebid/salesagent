"""TaskManagementEnv — real-DB list_tasks client-delegation checks.

Buyer-visible task behavior is graded by TaskReviewEnv through the existing
multi-tool client on A2A, MCP, REST and e2e_rest. This small environment keeps
list_tasks as its default tool for the shared harness-delegation contract.
Requires the integration_db fixture.
"""

from __future__ import annotations

from tests.harness._base import IntegrationEnv


class TaskManagementEnv(IntegrationEnv):
    """Integration test environment for list_tasks.

    No patches -- list_tasks reads real WorkflowStep rows via WorkflowUoW.
    """

    # Dispatch declaration: the base owns call_mcp/call_a2a and this env DELEGATES to the
    # client core. It kept a deliver_mcp override under FIXME(#2201) because production's
    # list_tasks wire omitted the pinned-required query_summary and pagination, so the
    # core's parse-back raised. #2201 landed; the response extends the pinned
    # ListTasksResponse now, the parse succeeds, and the override and its
    # _KNOWN_DELIVER_OVERRIDES row are both gone.
    MCP_TOOL = "list_tasks"
    RESPONSE_MODEL = dict

    EXTERNAL_PATCHES: dict[str, str] = {}

    def _configure_mocks(self) -> None:
        """No mocks needed -- real WorkflowUoW."""

    # Buyer behavior reaches the registered tool through the shared client.
    # No direct implementation-call shortcut or transport override is needed.
