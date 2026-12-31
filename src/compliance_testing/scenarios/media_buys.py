"""Slice 2: ``seed_media_buy`` and ``force_media_buy_purge``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.compliance_testing.media_buys import purge_media_buy, seed_media_buy
from src.compliance_testing.scenarios._base import ScenarioBase, required, seeded

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


class MediaBuyScenarios(ScenarioBase):
    async def seed_media_buy(
        self,
        fixture: dict[str, Any] | None = None,
        media_buy_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_media_buy")
        return seeded(seed_media_buy(identity, required(media_buy_id, "media_buy_id"), fixture or {}))

    async def force_media_buy_purge(
        self,
        media_buy_id: str,
        *,
        account: dict[str, Any] | None = None,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        # An authenticated caller can target a buy by id without naming its account.
        # With no caller the same sandbox gate as a seed must refuse before any lookup.
        identity = self._caller or self._writable("force_media_buy_purge")
        target = self._account.account.account_id if self._account is not None else None
        return purge_media_buy(identity, required(media_buy_id, "media_buy_id"), account_id=target)
