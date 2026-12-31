"""Slice 3a: ``force_task_completion``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.compliance_testing.scenarios._base import ScenarioBase
from src.compliance_testing.tasks import complete_task

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class TaskScenarios(ScenarioBase):
    async def force_task_completion(
        self,
        task_id: str,
        result: dict[str, Any],
        *,
        account: dict[str, Any] | None = None,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("force_task_completion")
        # Finish notification delivery before the controller's request loop exits.
        import asyncio

        return (await asyncio.to_thread(complete_task, identity, task_id, result)).body()
