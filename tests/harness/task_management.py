"""Task fixtures shared by list_tasks, get_task_status and complete_task.

The UC-027 steps use the harness client to select each tool on the scenario's
transport. Integration callers default to list_tasks.
"""

from __future__ import annotations

from tests.harness._base import IntegrationEnv


class TaskManagementEnv(IntegrationEnv):
    """Integration test environment for list_tasks.

    No patches -- list_tasks reads real WorkflowStep rows via WorkflowUoW.
    """

    MCP_TOOL = "list_tasks"
    RESPONSE_MODEL = dict

    EXTERNAL_PATCHES: dict[str, str] = {}

    def _configure_mocks(self) -> None:
        """No mocks needed -- real WorkflowUoW."""
