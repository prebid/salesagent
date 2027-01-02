"""The mock adapter's settings: what a seller configures for the simulating ad server."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.adapters.base import AdapterSettings


class TestBehavior(BaseModel):
    """Faults the simulating adapter raises on purpose (docs/adapters/mock/README.md).

    BDD Given steps store it on the tenant's record so the Docker-hosted mock raises the faults
    the in-process mock raises through ``side_effect``. Every field is a knob the adapter reads;
    an unknown knob is refused, because one that never fires turns a refusal scenario green for
    nothing.
    """

    __test__ = False  # not a pytest test class

    model_config = ConfigDict(extra="forbid")

    fail_on_create: bool = False
    fail_on_upload: bool = False
    fail_on_update: bool = False
    fail_on_delivery: bool = False
    #: One ``update_media_buy`` action to fail, so a request reaches the ad server once and is
    #: refused on a later call. A value naming no update action is refused when it is read.
    fail_on_update_action: str | None = None
    #: The wait a throttled ad server names; set, the injected fault is RATE_LIMITED.
    rate_limit_retry_after: int | None = None
    #: The class of the injected fault, by the recovery the pinned code carries.
    recovery: Literal["transient", "terminal", "correctable"] = "transient"
    reject_on_create: bool = False
    rejection_reason: str | None = None


class DeliverySimulation(BaseModel):
    """Whether a new buy starts the delivery simulator, and how fast it runs."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: Simulated seconds per real second: 3600 runs an hour of delivery each second.
    time_acceleration: int = 3600
    update_interval_seconds: float = 1.0


class Settings(AdapterSettings):
    """The mock adapter's settings.

    ``currencies`` are the currencies a buy may be in; ``None`` accepts any currency, as a real ad
    server does before its network currency is known.
    """

    POSTED_NAMES: ClassVar[Mapping[str, str]] = {"mock_manual_approval": "manual_approval_required"}

    test_behavior: TestBehavior | None = None
    delivery_simulation: DeliverySimulation = Field(default_factory=DeliverySimulation)
    currencies: list[str] | None = None
    #: Whether the simulator takes creatives onto booked orders, as the ad server it stands in
    #: for does. Set only by the factory, for a sandbox account (``adapter_factory._build``);
    #: never stored.
    traffics_creatives: bool = Field(default=False, exclude=True)

    def is_configured(self) -> bool:
        """Only in a testing deployment: the simulating ad server serves no real buyer."""
        from src.core.config import get_settings

        return get_settings().mock_adapter_counts_as_configured

    def supported_currencies(self) -> frozenset[str] | None:
        return frozenset(self.currencies) if self.currencies is not None else None
