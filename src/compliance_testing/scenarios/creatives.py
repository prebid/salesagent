"""Slice 2: ``seed_creative``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.compliance_testing.creatives import seed_creative
from src.compliance_testing.scenarios._base import ScenarioBase, required, seeded

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class CreativeScenarios(ScenarioBase):
    async def seed_creative(
        self,
        fixture: dict[str, Any] | None = None,
        creative_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_creative")
        return seeded(seed_creative(identity, required(creative_id, "creative_id"), fixture or {}))
