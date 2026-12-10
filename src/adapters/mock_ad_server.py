"""Registered simulator implementing the same nine operations as live vendors."""

from collections.abc import Iterator, Sequence
from typing import Any, Literal

from pydantic import Field

from src.adapters.base import (
    AdapterCapabilities,
    AdServerAdapter,
    BaseConnectionConfig,
    BaseProductConfig,
    TargetingCapabilities,
)
from src.adapters.constants import REQUIRED_UPDATE_ACTIONS
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    CatalogEntry,
    CreativePlan,
    DeliveryReport,
    PackageChange,
    Placement,
    Plan,
    PlanRefusal,
    SnapshotReport,
    TraffickedCreative,
    UpdatePlan,
)
from src.core.errors.details import RejectionReasonDetails
from src.core.exceptions import AdCPValidationError
from src.core.schemas import ReportingPeriod
from src.services.ai.config import SellerAIConfig

from . import mock_operations
from .mock_operations import simulate_breakdowns as simulate_breakdowns


class MockConnectionConfig(BaseConnectionConfig):
    """Explicit simulator inputs; seller approval is resolved by core."""

    test_behavior: dict[str, Any] = Field(default_factory=dict, description="Explicit simulator vendor failure inputs.")


class MockDeliverySimulation(BaseProductConfig):
    enabled: bool = False
    time_acceleration: int = Field(default=3600, ge=1, le=86400)
    update_interval_seconds: float = Field(default=1, ge=0.1, le=60)


class MockProductConfig(BaseProductConfig):
    """The simulator's stored authoring formats, including historical percent UI inputs.

    Fractional ``viewability``/``scenario`` and percent ``viewability_rate``/``test_mode``
    remain distinct fields. No scale is silently guessed or rewritten at this boundary.
    """

    daily_impressions: int = Field(default=10000, ge=0)
    fill_rate: float = Field(default=0.85, ge=0, le=100)
    ctr: float = Field(default=0.02, ge=0, le=100)
    viewability: float = Field(default=0.65, ge=0, le=1)
    viewability_rate: float | None = Field(default=None, ge=0, le=100)
    scenario: Literal["normal", "high_demand", "degraded", "outage"] = "normal"
    test_mode: Literal["normal", "high_demand", "degraded", "outage"] | None = None
    latency_ms: int = Field(default=50, ge=0, le=60000)
    error_rate: float = Field(default=0.1, ge=0, le=100)
    price_variance: float = Field(default=10, ge=0, le=100)
    seasonal_factor: float = Field(default=1, ge=0.1, le=10)
    delivery_simulation: MockDeliverySimulation = Field(default_factory=MockDeliverySimulation)
    verbose_logging: bool = False
    predictable_ids: bool = False


class MockAdServer(AdServerAdapter[MockProductConfig]):
    advertiser_id: str | None = None

    def sync_catalog(self) -> Iterator[CatalogEntry]:
        return (
            CatalogEntry(kind=kind, object_id=identity, name=name)
            for kind, identity, name in mock_operations.BUILTIN_CATALOG
        )

    def plan(self, buy: BuyToPlace[MockProductConfig]) -> Plan | PlanRefusal:
        self._require_connection(buy.connection_id)
        return mock_operations.plan_buy(
            buy, supported_pricing=self.get_supported_pricing_models(), order_name_template=self._order_name_template
        )

    def execute(self, plan: Plan) -> Placement:
        self._raise_injected_failure("fail_on_create")
        self._raise_injected_rejection()
        if isinstance(plan, mock_operations.MockBuyPlan):
            self._require_connection(plan.buy.connection_id)
        return mock_operations.execute_buy(
            plan,
            tenant_ai_config=self._tenant_ai_config,
            tenant_id=self.tenant_id,
            principal_id=self.principal.principal_id,
        )

    def plan_update(self, placed: Placement, changes: Sequence[PackageChange]) -> UpdatePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return mock_operations.plan_update(placed, changes)

    def execute_update(self, plan: UpdatePlan) -> Placement:
        self._raise_injected_failure("fail_on_update")
        if isinstance(plan, mock_operations.MockUpdatePlan):
            self._require_connection(plan.placed.connection_id)
        return mock_operations.execute_update(plan, before_change=self._update_failure_for_change)

    def _update_failure_for_change(self, change: PackageChange) -> None:
        action = None
        if change.kind == "budget":
            action = "update_package_budget"
        elif change.kind == "pause":
            target = "media_buy" if change.package_id is None else "package"
            action = f"{'pause' if change.paused else 'resume'}_{target}"
        elif change.kind == "activate":
            action = "activate_order"
        elif change.kind == "cancel":
            action = "archive_order"
        self._raise_injected_failure("fail_on_update", update_action=action)

    def plan_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> CreativePlan | PlanRefusal:
        self._require_connection(placed.connection_id)
        return mock_operations.plan_creatives(placed, assignments)

    def execute_creatives(self, plan: CreativePlan) -> Sequence[TraffickedCreative]:
        self._raise_injected_failure("fail_on_upload")
        if isinstance(plan, mock_operations.MockCreativePlan):
            self._require_connection(plan.placed.connection_id)
        return mock_operations.execute_creatives(plan)

    def report(self, placed: Placement, period: ReportingPeriod) -> DeliveryReport:
        self._require_connection(placed.connection_id)
        return mock_operations.report(placed, period, self._simulation_source)

    def snapshot(self, placed: Sequence[Placement]) -> SnapshotReport:
        for placement in placed:
            self._require_connection(placement.connection_id)
        return mock_operations.snapshot(placed, self._simulation_source)

    """
    A mock ad server that simulates the lifecycle of a media buy.
    It conforms to the AdServerAdapter interface.
    """

    adapter_name = "mock"

    # Mock adapter supports all common channels for testing
    # V3 channel names: display, olv, streaming_audio, social
    default_channels = ["display", "olv", "streaming_audio", "social"]

    # Mock adapter uses simulated measurement for testing
    default_delivery_measurement = {
        "provider": "mock",
        "notes": "Simulated delivery measurement for testing",
    }

    # Schema and capabilities
    connection_config_class = MockConnectionConfig
    product_config_class = MockProductConfig
    capabilities = AdapterCapabilities(
        supports_inventory_sync=False,
        supports_inventory_profiles=False,
        inventory_entity_label="Mock Items",
        supports_custom_targeting=False,
        supports_geo_targeting=True,
        supports_dynamic_products=False,
        supported_pricing_models=["cpm", "vcpm", "cpcv", "cpp", "cpc", "cpv", "flat_rate"],
        supports_webhooks=False,
        supports_realtime_reporting=True,
        supports_creative_trafficking=True,
    )

    # Supported targeting dimensions (mock supports everything)
    SUPPORTED_DEVICE_TYPES = {"mobile", "desktop", "tablet", "ctv", "dooh", "audio"}
    SUPPORTED_MEDIA_TYPES = {"olv", "display", "social", "streaming_audio", "dooh"}

    def __init__(
        self,
        config,
        principal,
        creative_engine=None,
        tenant_id=None,
        *,
        order_name_template: str | None,
        tenant_ai_config: SellerAIConfig,
        simulation_source: mock_operations.SimulationSource | None = None,
    ):
        """Initialize mock adapter with GAM-like objects.

        ``order_name_template`` and ``tenant_ai_config`` come off the tenant
        (``TenantContext``) for the order name; ``None`` is the default template and
        "configured nothing". Both are required, so a construction that leaves them out
        is a type error rather than a seller whose template and AI are silently dropped.
        """
        super().__init__(config, principal, creative_engine, tenant_id)
        self._order_name_template = order_name_template
        self._tenant_ai_config = tenant_ai_config
        self._simulation_source = simulation_source

        # Approval and workflow state are owned by core.

    @staticmethod
    def get_supported_pricing_models() -> set[str]:
        """Mock adapter supports all pricing models (AdCP PR #88)."""
        return {"cpm", "vcpm", "cpcv", "cpp", "cpc", "cpv", "flat_rate"}

    @staticmethod
    def get_targeting_capabilities() -> TargetingCapabilities:
        """Mock adapter supports all targeting for testing flexibility."""
        return TargetingCapabilities(
            geo_countries=True,
            geo_regions=True,
            nielsen_dma=True,
            us_zip=True,
            us_zip_plus_four=True,
            ca_fsa=True,
            ca_full=True,
            gb_outward=True,
            gb_full=True,
            de_plz=True,
            ch_plz=True,
            at_plz=True,
            fr_code_postal=True,
            au_postcode=True,
            eurostat_nuts2=True,
            uk_itl1=True,
            uk_itl2=True,
        )

    @property
    def _test_behavior(self) -> dict[str, Any]:
        """The tenant's injected ``test_behavior``, as the adapter factory read it off ``adapter_config``.

        BDD Given steps write it via ``AdapterConfigFactory`` so the Docker-hosted mock adapter
        raises the faults the in-process mock raises through ``side_effect``. It arrives in
        ``self.config`` (``_simulating_adapter_config``) rather than through a read of the
        adapter's own: the adapter runs inside the caller's open unit of work, and the first
        ``get_db_session()`` opened there closes that unit's session (#1644, #2647).
        """
        return self.config.get("test_behavior") or {}

    def _raise_injected_failure(self, flag: str, *, update_action: str | None = None) -> None:
        """Raise the DB-injected adapter failure when ``flag`` is set.

        BDD Given steps persist failure injection (fail_on_create /
        fail_on_update / fail_on_upload + message/recovery/details) into
        AdapterConfig test_behavior so the Docker-hosted adapter reproduces
        the same fault the in-process mock raises via side_effect. No-op when
        the flag is absent.

        ``fail_on_update_action`` names ONE ``update_media_buy`` action to fail, so a
        request can reach the ad server once and be refused on a later call: the
        update tool calls the adapter once per package change and once for the
        campaign pause. *update_action* is the action of the call being made. A value
        that names no update action is refused rather than never matching, because a
        knob that silently never fires turns a refusal scenario green for nothing.

        The buyer suggestion reaches error.json's top-level position on its own,
        because the raised code resolves it from CODE_TABLE. This used to pass a
        first-class ``suggestion=`` param for that; the param was deleted
        (salesagent-3dawm.12) and the derivation replaced it, so a copy buried in
        ``details`` is still wrong but there is no longer anything to hand over.
        The injected ``recovery`` knob selects the exception CLASS rather than a
        wire value (#1802): ``recovery`` is derived from the raised code, so
        "give me a terminal failure" is expressible only as "raise the class the
        pin classifies terminal". ``error_details``/``error_message`` from test
        behavior are server-side diagnostics and ride ``internal_detail``.
        """
        from src.core.exceptions import (
            AdCPAdapterError,
            AdCPConfigurationError,
            AdCPRateLimitError,
        )

        test_behavior = self._test_behavior
        fires = bool(test_behavior.get(flag))
        targeted = test_behavior.get("fail_on_update_action")
        if update_action is not None and targeted is not None:
            if targeted not in REQUIRED_UPDATE_ACTIONS:
                raise AdCPConfigurationError()
            fires = fires or targeted == update_action
        if not fires:
            return

        # A throttled ad server is its own fault, not a recovery class: RATE_LIMITED shares
        # ``transient`` with SERVICE_UNAVAILABLE, so the recovery knob below cannot select it.
        # The knob carries the wait the ad server named, which the buyer receives as
        # ``retry_after``.
        rate_limit_retry_after = test_behavior.get("rate_limit_retry_after")
        if rate_limit_retry_after is not None:
            raise AdCPRateLimitError(retry_after=int(rate_limit_retry_after))

        # The injected knob selects a CLASS, not a recovery value. ``recovery`` is
        # derived from the wire code now, so "give me a terminal failure" is
        # expressible only as "raise the class the pin classifies terminal" — which
        # is the invariant this epic exists to establish, holding for injected test
        # failures exactly as it does for real ones.
        recovery_to_class = {
            "transient": AdCPAdapterError,  # SERVICE_UNAVAILABLE
            "terminal": AdCPConfigurationError,  # CONFIGURATION_ERROR
            "correctable": AdCPValidationError,  # VALIDATION_ERROR
        }
        requested = test_behavior.get("recovery", "transient")
        try:
            error_cls = recovery_to_class[requested]
        except KeyError:
            # No Quiet Failures: a misspelt knob used to sail through as a free
            # string on the wire (the "retryable" spelling did exactly that).
            # Typed, not ValueError: a bad knob is deployment/test configuration,
            # which is what CONFIGURATION_ERROR means, and src/ may not grow new
            # bare ValueError raises (test_architecture_no_value_error_in_impl).
            # The rejected spelling is a test fixture's own string and stays off
            # the buyer's wire; the class and code are the whole diagnosis.
            raise AdCPConfigurationError() from None

        # The injected error_message is fault-injection text, not a cause: it
        # neither reaches the buyer's wire nor the server log. Selecting the
        # exception class is what the knob does.
        raise error_cls()

    def _raise_injected_rejection(self) -> None:
        """Raise a SELLER REJECTION when the injected ``reject_on_create`` flag is set.

        Sibling of :meth:`_raise_injected_failure`, and it exists for the same reason: the
        E2E path runs this real adapter inside Docker, so a BDD Given can only reach it
        through ``AdapterConfig.config_json["test_behavior"]``. Without this, a rejection
        could only be produced in-process (via the harness MagicMock) and the e2e_rest
        transport would silently grade nothing.

        A rejection is NOT an adapter failure: it is a seller decision, so it raises
        AdCPMediaBuyRejectedError (MEDIA_BUY_REJECTED, terminal) rather than
        AdCPAdapterError. The buyer-facing reason rides ``details`` — the buyer needs to
        know WHY the seller declined, and the sentence is a function of the code.

        The adapter's other rejection trigger, ``approval_simulation``, is reachable only
        from the sync-with-delay and async workflow paths, never from
        ``_create_media_buy_immediate`` — so it cannot serve a scenario that dispatches an
        immediate create.
        """
        test_behavior = self._test_behavior
        if not test_behavior.get("reject_on_create"):
            return
        from src.core.exceptions import AdCPMediaBuyRejectedError

        reason = test_behavior.get("rejection_reason")
        raise AdCPMediaBuyRejectedError(details=RejectionReasonDetails(rejection_reason=reason) if reason else None)
