import logging
import random
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar, Literal, Self
from uuid import uuid4

logger = logging.getLogger(__name__)

# the pinned SDK: BrandManifest removed from CreateMediaBuyRequest; now uses BrandReference (brand field)
from pydantic import AliasChoices, AliasPath, Field, JsonValue

from src.adapters.base import (
    AdapterCapabilities,
    AdapterCreateRequest,
    AdapterCreateResult,
    AdapterUpdateResult,
    BaseConnectionConfig,
    BaseProductConfig,
    LegacyAdServerAdapter,
    TargetingCapabilities,
)
from src.adapters.connection_config import ManagedConnection
from src.adapters.constants import REQUIRED_UPDATE_ACTIONS
from src.adapters.utils.pricing import resolve_package_rate
from src.core.adapter_delivery import CachedLineItemStats, MediaBuyDeliveryInputs
from src.core.adapter_product import LegacyProductInputs
from src.core.adapter_types import (
    AssignmentToTraffic,
    BuyToPlace,
    ConnectionConfig,
    CreativeTrafficSuccess,
    NoProductConfig,
    PackageToPlace,
    Placement,
    PlatformCreative,
    ProductConfig,
    TraffickedCreative,
)
from src.core.errors.codes import ErrorCode
from src.core.errors.details import (
    CapabilityRefusalDetails,
    CreativeRejectionDetails,
    EntityRefDetails,
    ErrorProblem,
    RejectionReasonDetails,
    ValidationDetails,
)
from src.core.exceptions import (
    AdCPAdapterError,
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPCreativeRejectedError,
    AdCPMediaBuyNotFoundError,
    AdCPMediaBuyRejectedError,
    AdCPServiceUnavailableError,
    AdCPValidationError,
)
from src.core.helpers.brand_key import brand_key_parts
from src.core.resolved_identity import ResolvedIdentity
from src.core.schemas import (
    AdapterGetMediaBuyDeliveryResponse,
    AffectedPackage,
    AssetStatus,
    CheckMediaBuyStatusResponse,
    DeliveryTotals,
    MediaPackage,
    ReportingPeriod,
    Snapshot,
)
from src.core.security.webhook_egress import deliver_webhook
from src.core.stored_package import StoredPackage, stored_package
from src.core.traffic_carrier import AdapterCreativeAsset, CreativesByPackage, TrafficSize
from src.core.validation_helpers import package_field_path
from src.services.ai.config import SellerAIConfig


def simulate_breakdowns(impressions: float, spend: float) -> tuple[list[dict], list[dict], list[dict]]:
    """Return deterministic geo + device_type + placement splits for mock delivery data.

    Weights are distinct and descending so sort/truncation behaviour is
    verifiable in tests.  Real adapters replace this with actual platform data.

    THE PLACEMENT SPLIT LIVES HERE RATHER THAN IN THE DELIVERY TOOL. It used to be
    synthesized inside ``_build_placement_breakdown`` whenever an adapter reported no
    per-placement rows, which gave the sort tests their multi-row input at the cost of
    returning three invented placement ids to every real tenant's buyers. Supplying it
    from the mock adapter puts the test input in a fixture and leaves the production path
    reporting only what an ad server actually said. ``clicks`` is populated for the same
    reason it was before -- so ``sort_by=clicks`` is a substantive ordering rather than a
    vacuous all-null sort -- but now only for a tenant that chose the mock adapter.

    Returns:
        (geo, device_type, placement) — raw dicts ready for AdapterPackageDelivery.
    """
    device_type = [
        {"device_type": "mobile", "impressions": impressions * 0.50, "spend": spend * 0.50},
        {"device_type": "desktop", "impressions": impressions * 0.35, "spend": spend * 0.35},
        {"device_type": "tablet", "impressions": impressions * 0.15, "spend": spend * 0.15},
    ]
    _geo_codes = ["US", "GB", "DE", "FR", "CA", "AU", "JP", "BR", "IN", "MX"]
    _geo_weights = [0.30, 0.15, 0.12, 0.10, 0.08, 0.07, 0.06, 0.05, 0.04, 0.03]
    geo = [
        {
            "geo_code": geo_code,
            "geo_level": "country",
            "impressions": impressions * weight,
            "spend": spend * weight,
        }
        for geo_code, weight in zip(_geo_codes, _geo_weights, strict=False)
    ]
    placement = [
        {
            "placement_id": placement_id,
            "impressions": impressions * weight,
            "spend": spend * weight,
            "clicks": round(impressions * weight * 0.01, 4),
        }
        for weight, placement_id in ((0.5, "plc_a"), (0.3, "plc_b"), (0.2, "plc_c"))
    ]
    return geo, device_type, placement


class MockConnectionConfig(BaseConnectionConfig):
    """Declared simulation inputs; approval policy belongs to core."""

    test_behavior: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Explicit operation simulation behavior",
        validation_alias=AliasChoices("test_behavior", AliasPath("config_document", "test_behavior")),
    )
    delivery_simulation: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Delivery simulation parameters",
        validation_alias=AliasChoices("delivery_simulation", AliasPath("config_document", "delivery_simulation")),
    )


class MockProductConfig(BaseProductConfig):
    """Product config for Mock adapter simulation parameters."""

    daily_impressions: int = Field(default=10000, ge=0)
    fill_rate: float = Field(default=0.85, ge=0.0, le=1.0)
    ctr: float = Field(default=0.02, ge=0.0, le=1.0)
    viewability: float = Field(default=0.65, ge=0.0, le=1.0)
    scenario: str = Field(default="normal")


class MockAdServer(LegacyAdServerAdapter[NoProductConfig]):
    """
    A mock ad server that simulates the lifecycle of a media buy.
    It conforms to the AdServerAdapter interface.
    """

    key = "mock"
    managed_connection = ManagedConnection(
        provisioning_advertiser_template="mock_{tenant_id}",
        settings_review=("mock_manual_approval", "mock_manual_approval_required"),
    )
    legacy_review_required_field: ClassVar[str | None] = "mock_manual_approval_required"
    adapter_name = "mock"
    legacy_core_only_changes = True
    legacy_serving_holds = True
    legacy_creative_trackers = True
    legacy_creative_weights = True
    legacy_creative_reuse = True
    update_handlers = {
        **LegacyAdServerAdapter.update_handlers,
        "flight": "_legacy_core_change",
        "targeting": "_legacy_core_change",
        "pacing": "_legacy_core_change",
        "cancel": "_legacy_core_change",
    }

    def _legacy_require_identity(self, advertiser_id: str) -> None:
        # Typed instances honor core's selected binding. Mapping callers retain
        # the legacy simulator's unbound execution until their cutover.
        if self.connection_config is not None:
            super()._legacy_require_identity(advertiser_id)

    def _legacy_set_serving(self, platform_creative_id: str, *, serving: bool) -> None:
        # The mock has no separate association state: core's hold/clear state is authoritative.
        return None

    # Mock adapter supports all common channels for testing
    # V3 channel names: display, olv, streaming_audio, social
    default_channels = ["display", "olv", "streaming_audio", "social"]

    # Mock adapter uses simulated measurement for testing
    default_delivery_measurement = {
        "provider": "mock",
        "notes": "Simulated delivery measurement for testing",
    }
    _media_buys: dict[str, dict[str, Any]] = {}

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
        supports_webhooks=False,
        supports_realtime_reporting=True,
        supports_delivery_simulation=True,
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
        advertiser_id: str | None = None,
    ):
        """Initialize mock adapter with GAM-like objects.

        ``order_name_template`` and ``tenant_ai_config`` come off the tenant
        (``TenantContext``) for the order name; ``None`` is the default template and
        "configured nothing". Both are required, so a construction that leaves them out
        is a type error rather than a seller whose template and AI are silently dropped.
        """
        super().__init__(config, principal, creative_engine, tenant_id, advertiser_id=advertiser_id)
        self._order_name_template = order_name_template
        self._tenant_ai_config = tenant_ai_config

        # Initialize HITL configuration from principal's platform_mappings
        self._initialize_hitl_config()

    @classmethod
    def from_connection_config(
        cls, config: ConnectionConfig, *, identity: ResolvedIdentity, advertiser_id: str | None = None
    ) -> Self:
        cls._check_connection_config(config)
        return cls(
            config,
            identity.principal,
            tenant_id=identity.tenant_id,
            order_name_template=identity.tenant.order_name_template,
            tenant_ai_config=identity.tenant.ai_config,
            advertiser_id=advertiser_id,
        )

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

    def validate_media_buy_request(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime | Literal["asap"],
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> list[ErrorProblem]:
        """Validate media buy request with GAM-like validation rules.

        The GAM-shaped tokens these checks used to append -- "NotNullError.NULL @
        lineItem[0].endDateTime" and friends -- were an ad server's internal error
        vocabulary reaching a buyer as prose. They are structured now
        (salesagent-rys3u.4): the same facts, in fields a machine can read, with the
        sentence coming from CODE_TABLE.
        """
        problems = super().validate_media_buy_request(
            request, packages, start_time, end_time, package_pricing_info, creatives_by_package=creatives_by_package
        )

        # Date validation (like GAM)
        if start_time != "asap" and start_time >= end_time:
            problems.append(
                ErrorProblem(
                    code=ErrorCode.VALIDATION_ERROR,
                    field="end_time",
                    rejected_value=end_time.isoformat(),
                )
            )

        # Goal validation (like GAM limits)
        for pkg_index, package in enumerate(packages):
            pricing_model = None
            if package_pricing_info and package.package_id in package_pricing_info:
                pricing_model = package_pricing_info[package.package_id].get("pricing_model")

            limit = 100000000 if pricing_model in ["cpcv", "cpv", "cpp"] else 1000000
            if package.impressions > limit:
                problems.append(
                    ErrorProblem(
                        code=ErrorCode.VALIDATION_ERROR,
                        subject_type="package",
                        subject_id=package.package_id,
                        field=package_field_path("impressions", pkg_index),
                        rejected_value=str(package.impressions),
                    )
                )

        # Budget validation (AdCP v2.2.0: sum package budgets)
        budget_amount = request.total_budget
        if budget_amount > 0:
            if budget_amount > 1000000:
                problems.append(
                    ErrorProblem(
                        code=ErrorCode.VALIDATION_ERROR,
                        field="budget",
                        rejected_value=str(budget_amount),
                    )
                )
        else:
            problems.append(
                ErrorProblem(
                    code=ErrorCode.VALIDATION_ERROR,
                    field="budget",
                    rejected_value=str(budget_amount),
                )
            )

        return problems

    def _initialize_hitl_config(self):
        """Initialize Human-in-the-Loop configuration from principal platform_mappings."""
        # Extract HITL config from principal's mock platform mapping
        mock_mapping = self.principal.platform_mappings.get("mock", {})
        self.hitl_config = mock_mapping.get("hitl_config", {})

        # Parse HITL settings with defaults
        self.hitl_enabled = self.hitl_config.get("enabled", False)
        self.hitl_mode = self.hitl_config.get("mode", "sync")  # "sync" | "async" | "mixed"

        # Sync mode settings
        sync_settings = self.hitl_config.get("sync_settings", {})
        self.sync_delay_ms = sync_settings.get("delay_ms", 2000)
        self.streaming_updates = sync_settings.get("streaming_updates", True)
        self.update_interval_ms = sync_settings.get("update_interval_ms", 500)

        # Async mode settings
        async_settings = self.hitl_config.get("async_settings", {})
        self.async_auto_complete = async_settings.get("auto_complete", False)
        self.async_auto_complete_delay_ms = async_settings.get("auto_complete_delay_ms", 10000)
        self.async_webhook_url = async_settings.get("webhook_url")
        self.webhook_on_complete = async_settings.get("webhook_on_complete", True)

        # Per-operation mode overrides
        self.operation_modes = self.hitl_config.get("operation_modes", {})

        # Approval simulation settings
        approval_sim = self.hitl_config.get("approval_simulation", {})
        self.approval_simulation_enabled = approval_sim.get("enabled", False)
        self.approval_probability = approval_sim.get("approval_probability", 0.8)
        self.rejection_reasons = approval_sim.get(
            "rejection_reasons",
            [
                "Budget exceeds limits",
                "Invalid targeting parameters",
                "Creative policy violation",
                "Inventory unavailable",
            ],
        )

        if self.hitl_enabled:
            self.log(f"🤖 HITL mode enabled: {self.hitl_mode}")
            if self.hitl_mode == "mixed":
                self.log(f"   Operation overrides: {self.operation_modes}")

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
        from src.core.exceptions import AdCPRateLimitError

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

    def _validate_targeting(self, targeting_overlay):
        """Apply the same simulation constraints during preflight and execution."""
        if targeting_overlay.device_form_factors:
            raise AdCPCapabilityNotSupportedError(
                details=CapabilityRefusalDetails(
                    capability="device_type_any_of" if targeting_overlay.device_type_any_of else "device_platform",
                    rejected_value=targeting_overlay.device_form_factors,
                )
            )
        for capability in ("os_any_of", "browser_any_of", "content_cat_any_of", "keywords_any_of"):
            value = getattr(targeting_overlay, capability, None)
            if value:
                raise AdCPCapabilityNotSupportedError(
                    details=CapabilityRefusalDetails(capability=capability, rejected_value=value)
                )
        return []

    @staticmethod
    def _require_unexpired_flight(end_time: datetime) -> None:
        """Time advances after planning and during a synchronous approval wait."""
        if end_time <= datetime.now(UTC):
            raise AdCPValidationError(field="end_time", details=ValidationDetails(rejected_value=end_time.isoformat()))

    def _get_operation_mode(self, operation_name: str) -> str:
        """Get the HITL mode for a specific operation."""
        if not self.hitl_enabled:
            return "immediate"

        # Check for operation-specific override
        if operation_name in self.operation_modes:
            return self.operation_modes[operation_name]

        # Use global mode
        return self.hitl_mode

    def _create_workflow_step(self, step_type: str, status: str, request_data: dict) -> dict[str, Any]:
        """Create a workflow step for async HITL operations."""
        from src.core.context_manager import get_context_manager

        # Get context manager and tenant info
        ctx_manager = get_context_manager()

        # Create a context for async operations if needed
        context = ctx_manager.create_context(
            tenant_id=self.tenant_id or "unknown", principal_id=self.principal.principal_id
        )

        # Create workflow step
        step = ctx_manager.create_workflow_step(
            context_id=context.context_id,
            step_type=step_type,
            tool_name=step_type.replace("mock_", ""),
            request_data=request_data,
            status=status,
            owner="mock_adapter",
        )

        # Return the step as dict for compatibility
        return {
            "step_id": step.step_id,
            "status": step.status,
            "tool_name": step.tool_name,
            "request_data": step.request_data,
        }

    def _stream_working_updates(self, operation_name: str, delay_ms: int):
        """Stream progress updates during synchronous HITL operation."""
        if not self.streaming_updates:
            return

        import time

        num_updates = max(1, delay_ms // self.update_interval_ms)

        for i in range(num_updates):
            progress = (i + 1) / num_updates * 100
            self.log(f"⏳ Processing {operation_name}... {progress:.0f}%")

            # Only sleep if not the last update
            if i < num_updates - 1:
                time.sleep(self.update_interval_ms / 1000)

    def _simulate_approval(self) -> tuple[bool, str | None]:
        """Simulate approval/rejection process."""
        if not self.approval_simulation_enabled:
            return True, None

        import random

        # Simulate approval probability
        approved = random.random() < self.approval_probability

        if approved:
            return True, None
        else:
            # Pick a random rejection reason
            reason = random.choice(self.rejection_reasons)
            return False, reason

    def _schedule_async_completion(self, step_id: str, delay_ms: int):
        """Schedule automatic completion of an async task (for testing)."""
        if not self.async_auto_complete:
            return

        # This is a simulation - in a real system this would use a proper
        # job queue like Celery, RQ, or similar
        import threading
        import time

        def complete_after_delay():
            time.sleep(delay_ms / 1000)

            try:
                from src.core.context_manager import get_context_manager

                ctx_manager = get_context_manager()

                # Simulate approval process
                approved, rejection_reason = self._simulate_approval()

                if approved:
                    ctx_manager.update_workflow_step(
                        step_id, status="completed", response_data={"status": "approved", "auto_completed": True}
                    )
                    self.log(f"✅ Auto-completed task {step_id}")
                else:
                    response_data = {
                        "status": "rejected",
                        "auto_completed": False,
                        "reason": rejection_reason,
                    }
                    ctx_manager.update_workflow_step(
                        step_id,
                        status="failed",
                        response_data=response_data,
                        error_message=f"Auto-rejected: {rejection_reason}",
                    )
                    self.log(f"❌ Auto-rejected task {step_id}: {rejection_reason}")

                # Send webhook if configured
                if self.webhook_on_complete and self.async_webhook_url:
                    self._send_completion_webhook(step_id, approved, rejection_reason)

            except Exception as e:
                self.log(f"⚠️ Error in async completion for {step_id}: {e}")

        # Start background thread for auto-completion
        thread = threading.Thread(target=complete_after_delay)
        thread.daemon = True
        thread.start()

    def _send_completion_webhook(self, step_id: str, approved: bool, rejection_reason: str | None = None):
        """Send webhook notification when async task completes.

        FIXME(#1291): this POSTs to a URL the buyer registered, so it is an AdCP
        webhook and must be authenticated by the mode that registration selects —
        through ``src.core.signing.webhook_sender_factory``, like the three
        production senders. It is not routed yet because the async-completion URL
        arrives on the adapter config rather than as a ``PushNotificationConfig``
        row, so which registration governs it is a decision, not a refactor
        (tracked as salesagent-hop4). Allowlisted in
        ``tests/unit/test_architecture_webhook_sender_boundary.py``.
        """
        if not self.async_webhook_url:
            return

        from datetime import UTC, datetime

        payload = {
            "event": "task_completed",
            "step_id": step_id,
            "principal_id": self.principal.principal_id,
            "status": "completed" if approved else "failed",
            "approved": approved,
            "rejection_reason": rejection_reason,
            "timestamp": datetime.now(UTC).isoformat(),
        }

        # Through the webhook module, not the raw seam. This notification is
        # unauthenticated by design — it is a dev adapter telling a local listener a
        # step finished — but "unauthenticated" is a value the module understands,
        # not a reason to skip it: the body still gets the canonical serialization,
        # the destination still gets checked, and the result is an outcome rather
        # than an exception to guess at. max_attempts=1 keeps the previous
        # behaviour: a step-completion ping that silently retries is noise.
        # No scheme/credentials: this notification is unauthenticated by design —
        # a dev adapter telling a local listener a step finished. deliver_webhook
        # takes the stored primitives, and their absence IS "unauthenticated"; it is
        # not a reason to bypass the module, which still owns the canonical body,
        # the destination check, and the outcome.
        outcome = deliver_webhook(
            self.async_webhook_url,
            payload,
            timeout=10.0,
            max_attempts=1,
        )
        if outcome.kind == "delivered":
            self.log(f"📤 Sent webhook notification for {step_id}")
        else:
            self.log(f"⚠️ Webhook failed for {step_id}: {outcome.kind} — {outcome.detail}")

    def create_media_buy(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
        *,
        creatives_by_package: CreativesByPackage | None = None,
        product_inputs: Mapping[str, LegacyProductInputs] | None = None,
    ) -> AdapterCreateResult:
        """Simulates the creation of a media buy using GAM-like templates.

        Args:
            request: Full create media buy request
            packages: Simplified package models
            start_time: Campaign start time
            end_time: Campaign end time
            package_pricing_info: Optional validated pricing info (AdCP PR #88)
                Maps package_id → {pricing_model, rate, currency, is_fixed, bid_price}

        Returns:
            AdapterCreateResult for the simulated media buy
        """
        self._require_unexpired_flight(end_time)
        self._validate_package_targeting(packages)

        from src.adapters.test_scenario_parser import has_test_keywords, parse_test_scenario

        # Check DB-driven test_behavior (injected by BDD Given steps for E2E)
        self._raise_injected_failure("fail_on_create")
        self._raise_injected_rejection()

        # Log pricing model info if provided (AdCP PR #88)
        if package_pricing_info:
            for pkg_id, pricing in package_pricing_info.items():
                self.log(
                    f"📊 Package {pkg_id} pricing: {pricing['pricing_model']} "
                    f"({pricing['currency']}, {'fixed' if pricing['is_fixed'] else 'auction'})"
                )

        # Keyword-based test orchestration (check brand.domain for test instructions)
        # Keywords: [REJECT:reason], [DELAY:N], [ASYNC], [HITL:Nm:outcome], [ERROR:msg], [QUESTION:text]
        # the pinned SDK: brand_manifest → brand (BrandReference with domain field)
        scenario = None
        test_message = None
        if request.brand:
            # Through the canonical accessor: `brand` is declared as the widened union
            # (BrandReference | dict | str), so reading `.domain` off it is wrong on two
            # of the three branches. The comment this replaces asserted the narrow branch.
            test_message = brand_key_parts(request.brand)[0] or None

        if test_message and isinstance(test_message, str) and has_test_keywords(test_message):
            scenario = parse_test_scenario(test_message, "create_media_buy")
            self.log(f"🧪 Test Scenario: {scenario}")

        # Execute test scenario if present
        if scenario:
            # Handle error simulation
            if scenario.error_message:
                raise AdCPAdapterError()

            # Handle rejection
            if scenario.should_reject:
                reason = scenario.rejection_reason
                raise AdCPMediaBuyRejectedError(
                    details=RejectionReasonDetails(rejection_reason=reason) if reason else None
                )

            # Handle question asking (return pending with question)
            if scenario.should_ask_question:
                # For question-asking scenario, return success with pending media_buy_id
                # The media buy hasn't been created yet - we need input first
                # The workflow_step_id will track this pending operation
                return AdapterCreateResult(
                    media_buy_id="pending",  # Placeholder for pending manual approval
                    creative_deadline=None,
                    packages=[],  # No packages yet - operation not complete
                )

            # Handle async mode
            if scenario.use_async:
                return self._create_media_buy_async(request, packages, start_time, end_time)

            # Handle delay
            if scenario.delay_seconds:
                import time

                self.log(f"⏱️ Test delay: {scenario.delay_seconds} seconds")
                time.sleep(scenario.delay_seconds)

            # Handle HITL simulation
            if scenario.simulate_hitl:
                self.log("👤 Simulating human-in-the-loop approval")
                # Use sync mode with delay
                original_delay = self.sync_delay_ms
                self.sync_delay_ms = (scenario.hitl_delay_minutes or 1) * 60 * 1000
                try:
                    result = self._create_media_buy_sync_with_delay(request, packages, start_time, end_time)
                finally:
                    self.sync_delay_ms = original_delay
                return result

        # If no AI scenario or scenario accepts, proceed with normal flow
        # HITL Mode Processing
        operation_mode = self._get_operation_mode("create_media_buy")

        if operation_mode == "async":
            return self._create_media_buy_async(request, packages, start_time, end_time)
        elif operation_mode == "sync":
            return self._create_media_buy_sync_with_delay(request, packages, start_time, end_time, package_pricing_info)

        # Continue with immediate processing (default behavior)
        return self._create_media_buy_immediate(request, packages, start_time, end_time, scenario, package_pricing_info)

    def _create_media_buy_async(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
    ) -> AdapterCreateResult:
        """Create media buy in async HITL mode."""
        self.log("🤖 Processing create_media_buy in ASYNC mode")

        # Create workflow step for async tracking
        request_data = {
            "request": request,
            "packages": packages,
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "operation": "create_media_buy",
        }

        step = self._create_workflow_step(
            step_type="mock_create_media_buy", status="pending", request_data=request_data
        )

        self.log(f"   Created workflow step: {step['step_id']}")

        # Schedule auto-completion if configured
        if self.async_auto_complete:
            self.log(f"   Auto-completion scheduled in {self.async_auto_complete_delay_ms}ms")
            self._schedule_async_completion(step["step_id"], self.async_auto_complete_delay_ms)
        else:
            self.log("   Manual completion required - use complete_task tool")

        # For async mode, return response without media_buy_id or packages
        # The media buy hasn't been created yet - it's being processed asynchronously
        # The workflow_step_id (from step['step_id']) will track this pending operation
        # Client can poll the step or wait for webhook notification when complete
        return AdapterCreateResult(
            media_buy_id="pending",  # Placeholder for async processing in progress
            creative_deadline=None,
            packages=[],  # No packages yet - operation not complete
        )

    def _create_media_buy_sync_with_delay(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        package_pricing_info: dict[str, dict] | None = None,
    ) -> AdapterCreateResult:
        """Create media buy in sync HITL mode with configurable delay."""
        self.log(f"🤖 Processing create_media_buy in SYNC mode ({self.sync_delay_ms}ms delay)")

        # Stream working updates during delay
        self._stream_working_updates("create_media_buy", self.sync_delay_ms)

        # Final delay to reach total configured delay
        import time

        if self.streaming_updates:
            remaining_delay = (
                self.sync_delay_ms - (self.sync_delay_ms // self.update_interval_ms) * self.update_interval_ms
            )
            if remaining_delay > 0:
                time.sleep(remaining_delay / 1000)
        else:
            time.sleep(self.sync_delay_ms / 1000)

        # Simulate approval if configured
        approved, rejection_reason = self._simulate_approval()
        if not approved:
            self.log(f"❌ Simulated rejection: {rejection_reason}")
            raise AdCPMediaBuyRejectedError(details=RejectionReasonDetails(rejection_reason=rejection_reason))

        # Continue with immediate processing
        self.log("✅ SYNC delay completed, proceeding with creation")
        return self._create_media_buy_immediate(
            request, packages, start_time, end_time, package_pricing_info=package_pricing_info
        )

    def _create_media_buy_immediate(
        self,
        request: AdapterCreateRequest,
        packages: list[MediaPackage],
        start_time: datetime,
        end_time: datetime,
        scenario=None,
        package_pricing_info: dict[str, dict] | None = None,
    ) -> AdapterCreateResult:
        """Create media buy immediately (original behavior)."""
        self._require_unexpired_flight(end_time)
        # DEBUG: Log packages received
        self.log(f"[DEBUG] MockAdapter._create_media_buy_immediate called with {len(packages)} packages")
        for idx, pkg in enumerate(packages):
            self.log(f"[DEBUG] Package {idx} input: package_id={pkg.package_id}, product_id={pkg.product_id}")

        # Generate a unique media_buy_id
        import uuid

        media_buy_id = f"buy_{request.po_number}" if request.po_number else f"buy_{uuid.uuid4().hex[:8]}"

        # Use tenant_id from adapter instance (set during construction)
        tenant_id = self.tenant_id or "unknown"

        from src.core.utils.naming import render_order_name

        order_name = render_order_name(
            self._order_name_template,
            request,
            packages,
            start_time,
            end_time,
            tenant_ai_config=self._tenant_ai_config,
            media_buy_id=media_buy_id,
        )

        # Default priority for campaigns (standard = 8, guaranteed = 4)
        priority = 4 if any(p.delivery_type == "guaranteed" for p in packages) else 8

        # Log operation start
        self.audit_logger.log_operation(
            operation="create_media_buy",
            principal_name=self.principal.name,
            principal_id=self.principal.principal_id,
            adapter_id=self.adapter_principal_id or "unknown",
            success=True,
            details={
                "media_buy_id": media_buy_id,
                "po_number": request.po_number,
                "flight_dates": f"{start_time.date()} to {end_time.date()}",
            },
        )

        # Calculate total budget from packages using pricing_info if available
        # Per AdCP v2.2.0: budget is at package level
        from src.core.schemas import extract_budget_amount

        total_budget = 0.0
        for p in packages:
            # First try to get budget from package (AdCP v2.2.0)
            if p.budget:
                budget_amount, _ = extract_budget_amount(p.budget)
                total_budget += budget_amount
            elif p.delivery_type == "guaranteed":
                # Fallback: calculate from CPM * impressions (legacy)
                total_budget += resolve_package_rate(p, package_pricing_info) * p.impressions / 1000

        self.log(f"Creating media buy with ID: {media_buy_id}")
        self.log(f"Order name: {order_name}")
        self.log(f"Campaign priority: {priority}")
        self.log(f"Budget: ${total_budget:,.2f}")
        self.log(f"Flight dates: {start_time.date()} to {end_time.date()}")

        self._record_media_buy(
            media_buy_id=media_buy_id,
            order_name=order_name,
            po_number=request.po_number,
            packages=packages,
            total_budget=total_budget,
            start_time=start_time,
            end_time=end_time,
            scenario=scenario.__dict__ if scenario else None,
        )
        self.log("✓ Media buy created successfully")
        self.log(f"  Campaign ID: {media_buy_id}")
        self.log(f"  Campaign Name: {order_name}")
        # Log successful creation
        self.audit_logger.log_success(f"Created Mock Order ID: {media_buy_id}")

        # Start delivery simulation if enabled in config
        self._start_delivery_simulation(
            media_buy_id=media_buy_id,
            tenant_id=tenant_id,
            start_time=start_time,
            end_time=end_time,
            total_budget=total_budget,
        )

        self.log(f"[DEBUG] MockAdapter: Returning {len(packages)} packages in response")
        return self._build_create_success(media_buy_id, packages)

    def _record_media_buy[P: ProductConfig](
        self,
        *,
        media_buy_id: str,
        order_name: str,
        po_number: str | None,
        packages: list[MediaPackage] | tuple[PackageToPlace[P], ...],
        total_budget: float | Decimal,
        start_time: datetime,
        end_time: datetime,
        scenario: dict[str, Any] | None = None,
        buy: BuyToPlace[P] | None = None,
        placement: Placement | None = None,
    ) -> None:
        """The shared recording step; callers own validation and external effects."""
        record: dict[str, Any] = {
            "id": media_buy_id,
            "name": order_name,
            "owner": self._simulation_owner,
            "po_number": po_number,
            "packages": packages,
            "total_budget": total_budget,
            "start_time": start_time,
            "end_time": end_time,
            "creatives": [],
            "test_scenario": scenario,
        }
        if buy is not None:
            record["buy"] = buy
            record["scope"] = (self.tenant_id, buy.advertiser_id, buy.connection_id)
            record["placement"] = deepcopy(placement)
        self._media_buys[media_buy_id] = record

    def execute_validated_simulation[P: ProductConfig](
        self,
        buy: BuyToPlace[P],
        *,
        planned_line_sizes: tuple[tuple[str, tuple[TrafficSize, ...]], ...] | None = None,
    ) -> Placement:
        """Record an accepted real plan without revalidating it against Mock rules.

        Only binding and execution-time expiry are checked here. Core retains
        ownership of approval, audit, scheduling and notifications. Typed records
        stay in the existing simulator store for scoped follow-up operations.
        """
        self._legacy_require_identity(buy.advertiser_id)
        self._require_unexpired_flight(buy.end_time)
        snapshot = deepcopy(buy)
        order_id = f"SIM_ORDER_{uuid4().hex}"
        # None leaves topology/slots unknown; an explicit empty projection
        # records zero lines. Preserve each supplied line's own slots and order.
        lines = (
            tuple((package.package_id, ()) for package in snapshot.packages)
            if planned_line_sizes is None
            else planned_line_sizes
        )
        line_ids: dict[str, list[str]] = {package.package_id: [] for package in snapshot.packages}
        sizes: dict[str, tuple[TrafficSize, ...]] | None = None if planned_line_sizes is None else {}
        for package_id, slots in lines:
            if package_id not in line_ids:
                raise AdCPConfigurationError(field="package_id")
            line_id = f"SIM_LINE_{uuid4().hex}"
            line_ids[package_id].append(line_id)
            if sizes is not None:
                sizes[line_id] = slots
        line_items = {package_id: tuple(ids) for package_id, ids in line_ids.items()}
        placed = Placement(
            connection_id=snapshot.connection_id,
            media_buy_id=snapshot.media_buy_id,
            advertiser_id=snapshot.advertiser_id,
            order_id=order_id,
            line_items=line_items,
            line_item_creative_sizes=sizes,
        )
        self._record_media_buy(
            media_buy_id=order_id,
            order_name=snapshot.po_number or snapshot.media_buy_id,
            po_number=snapshot.po_number,
            packages=snapshot.packages,
            total_budget=snapshot.total_budget,
            start_time=datetime.now(UTC) if snapshot.start_time == "asap" else snapshot.start_time,
            end_time=snapshot.end_time,
            buy=snapshot,
            placement=placed,
        )
        return placed

    @staticmethod
    def _record_creatives[T](buy: dict[str, Any], assets: Sequence[T]) -> list[T]:
        """Record exact received assets beneath public workflow/validation."""
        recorded = deepcopy(list(assets))
        buy["creatives"].extend(recorded)
        return recorded

    @property
    def _simulation_owner(self) -> tuple[str | None, str, str | None]:
        return self.tenant_id, self.principal_id, self.adapter_principal_id

    def known_simulation_buy(self, placed: Placement) -> dict[str, Any] | None:
        self._legacy_require_identity(placed.advertiser_id)
        buy = self._media_buys.get(placed.order_id)
        if buy is None:
            return None
        if (
            buy.get("owner") != self._simulation_owner
            or buy.get("scope") != (self.tenant_id, placed.advertiser_id, placed.connection_id)
            or buy.get("placement") != placed
        ):
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=placed.media_buy_id))
        return buy

    def require_simulation_buy(self, placed: Placement) -> dict[str, Any]:
        buy = self.known_simulation_buy(placed)
        if buy is None:
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=placed.media_buy_id))
        return buy

    def execute_validated_simulation_update(self, placed: Placement) -> Placement:
        """Acknowledge accepted changes; core owns the transactional state write."""
        self.require_simulation_buy(placed)
        return placed

    def execute_validated_simulation_creatives(
        self, placed: Placement, assignments: Sequence[AssignmentToTraffic]
    ) -> tuple[TraffickedCreative, ...]:
        """Record accepted uploads/reuse/holds without another content validator."""
        buy = self.require_simulation_buy(placed)
        results: list[TraffickedCreative] = []
        for assignment in assignments:
            references = assignment.platform_creatives
            if assignment.serving and assignment.creative.requires_upload:
                self._record_creatives(buy, (assignment.creative,))
                references = (
                    tuple(value.model_copy(update={"outdated": False}) for value in assignment.platform_creatives)
                    if assignment.platform_creatives
                    else (PlatformCreative(platform_creative_id=f"SIM_CREATIVE_{uuid4().hex}"),)
                )
            results.append(
                TraffickedCreative(
                    package_id=assignment.package_id,
                    creative_id=assignment.creative.creative_id,
                    outcome=CreativeTrafficSuccess(platform_creatives=references),
                )
            )
        return tuple(results)

    def add_creative_assets(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Simulates adding creatives with HITL support."""

        # Check DB-driven test_behavior (injected by BDD Given steps for E2E)
        self._raise_injected_failure("fail_on_upload")

        # HITL Mode Processing
        operation_mode = self._get_operation_mode("add_creative_assets")

        if operation_mode == "async":
            return self._add_creative_assets_async(media_buy_id, assets, today)
        elif operation_mode == "sync":
            return self._add_creative_assets_sync_with_delay(media_buy_id, assets, today)

        # Continue with immediate processing (default behavior)
        return self._add_creative_assets_immediate(media_buy_id, assets, today)

    def _add_creative_assets_async(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Add creative assets in async HITL mode."""
        self.log("🤖 Processing add_creative_assets in ASYNC mode")

        # Create workflow step for async tracking
        request_data = {
            "media_buy_id": media_buy_id,
            "assets": assets,
            "today": today.isoformat(),
            "operation": "add_creative_assets",
        }

        step = self._create_workflow_step(
            step_type="mock_add_creative_assets", status="pending", request_data=request_data
        )

        self.log(f"   Created workflow step: {step['step_id']}")
        self.log(f"   Processing {len(assets)} creative assets")

        # Schedule auto-completion if configured
        if self.async_auto_complete:
            self.log(f"   Auto-completion scheduled in {self.async_auto_complete_delay_ms}ms")
            self._schedule_async_completion(step["step_id"], self.async_auto_complete_delay_ms)
        else:
            self.log("   Manual completion required - use complete_task tool")

        # Return pending status for all assets
        return [AssetStatus(creative_id=asset["creative_id"], status="pending") for asset in assets]

    def associate_creatives(self, line_item_ids: list[str], platform_creative_ids: list[str]) -> list[dict[str, Any]]:
        """Associate already-uploaded creatives with line items (mock simulation)."""
        self.log(
            f"[cyan]Mock: Associating {len(platform_creative_ids)} creatives with {len(line_item_ids)} line items[/cyan]"
        )

        results = []
        for line_item_id in line_item_ids:
            for creative_id in platform_creative_ids:
                self.log(f"  ✓ Associated creative {creative_id} with line item {line_item_id}")
                results.append(
                    {
                        "line_item_id": line_item_id,
                        "creative_id": creative_id,
                        "status": "success",
                    }
                )

        return results

    def _add_creative_assets_sync_with_delay(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Add creative assets in sync HITL mode with configurable delay."""
        self.log(f"🤖 Processing add_creative_assets in SYNC mode ({self.sync_delay_ms}ms delay)")

        # Stream working updates during delay
        self._stream_working_updates("add_creative_assets", self.sync_delay_ms)

        # Final delay to reach total configured delay
        import time

        if self.streaming_updates:
            remaining_delay = (
                self.sync_delay_ms - (self.sync_delay_ms // self.update_interval_ms) * self.update_interval_ms
            )
            if remaining_delay > 0:
                time.sleep(remaining_delay / 1000)
        else:
            time.sleep(self.sync_delay_ms / 1000)

        # Simulate approval for each creative if configured
        approved_assets = []
        rejected_assets = []

        for asset in assets:
            approved, rejection_reason = self._simulate_approval()
            if approved:
                approved_assets.append(asset)
            else:
                rejected_assets.append((asset, rejection_reason))
                asset_id = asset.get("creative_id", "unknown")
                self.log(f"❌ Creative {asset_id} rejected: {rejection_reason}")

        if rejected_assets and not approved_assets:
            # All rejected
            raise AdCPCreativeRejectedError(
                # `reasons` is creative-rejected.json's own name for this.
                details=CreativeRejectionDetails(
                    reasons=[reason if reason else "unknown" for _, reason in rejected_assets]
                )
            )
        elif rejected_assets:
            # Some rejected - log warnings but continue with approved ones
            for asset, reason in rejected_assets:
                self.log(f"⚠️ Creative {asset['creative_id']} rejected: {reason}")

        # Continue with immediate processing for approved assets
        self.log(f"✅ SYNC delay completed, proceeding with {len(approved_assets)} approved creatives")
        return self._add_creative_assets_immediate(media_buy_id, approved_assets, today)

    @staticmethod
    def _approved_creative_status(asset: AdapterCreativeAsset) -> AssetStatus:
        # This uploader owns the simulated vendor object and its ID, including reuse.
        identifier = asset.get("platform_creative_id") or f"mock_creative_{uuid4().hex}"
        asset["platform_creative_id"] = identifier
        return AssetStatus(creative_id=asset["creative_id"], platform_creative_id=identifier, status="approved")

    def _add_creative_assets_immediate(
        self, media_buy_id: str, assets: list[AdapterCreativeAsset], today: datetime
    ) -> list[AssetStatus]:
        """Add creative assets immediately (original behavior)."""
        from src.adapters.test_scenario_parser import has_test_keywords, parse_test_scenario

        # Log operation. ``assets`` is the receipt: the dicts this ad server was HANDED,
        # recorded whole rather than counted.
        #
        # A count cannot answer the one question an audit trail of a creative push exists to
        # answer. Several fields of an uploaded asset appear in NO response the buyer ever
        # sees -- the click destination is the plain case, which is why losing it is silent
        # (the buy succeeds and the line item ships unclickable). With only
        # ``creative_count`` here, neither the buyer nor the seller can establish after the
        # fact what was sent, and the in-memory ``_media_buys[...]["creatives"]`` record
        # below dies with the process.
        #
        # It is also what makes the push observable across a process boundary, which is how
        # the e2e harness grades it: ``MediaBuyCreateEnv.uploaded_adapter_assets`` reads the
        # adapter's own mock in-process and this row on the live stack, where the adapter
        # runs inside the server container. Same fact, two sources, one assertion.
        #
        # KNOWN CEILING: the whole asset list goes into one JSON column, so a push of very
        # many creatives writes a large row. Unbounded deliberately -- a truncated receipt
        # is the failure mode this replaces -- and acceptable because this is the mock ad
        # server. A real adapter wanting the same record should bound it.
        self.audit_logger.log_operation(
            operation="add_creative_assets",
            principal_name=self.principal.name,
            principal_id=self.principal.principal_id,
            adapter_id=self.adapter_principal_id or "unknown",
            success=True,
            details={"media_buy_id": media_buy_id, "creative_count": len(assets), "assets": assets},
        )

        self.log(
            f"[bold]MockAdServer.add_creative_assets[/bold] for campaign '{media_buy_id}'",
        )
        self.log(f"Adding {len(assets)} creative assets")

        if media_buy_id not in self._media_buys:
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))

        recorded_assets = self._record_creatives(self._media_buys[media_buy_id], assets)
        self.log(f"✓ Successfully uploaded {len(assets)} creatives")

        # Process each creative individually with keyword-based test scenarios
        # Keywords: [APPROVE], [REJECT:reason], [ASK:field needed]
        results = []
        for asset in recorded_assets:
            creative_name = asset.get("name", "")

            # Check for test keywords in creative name
            if creative_name and has_test_keywords(creative_name):
                scenario = parse_test_scenario(creative_name, "sync_creatives")

                # Handle rejection
                if scenario.should_reject:
                    reason = scenario.rejection_reason or "Test rejection"
                    self.log(f"   ❌ Rejecting creative '{creative_name}' - {reason}")
                    results.append(AssetStatus(creative_id=asset["creative_id"], status="rejected"))
                    continue

                # Handle creative-specific actions
                if scenario.creative_actions:
                    action = scenario.creative_actions[0]
                    action_type = action.get("action", "approve")
                    reason = action.get("reason", "")

                    if action_type == "ask_for_field":
                        self.log(f"   ❓ Asking for field in creative '{creative_name}' - {reason}")
                        results.append(AssetStatus(creative_id=asset["creative_id"], status="pending"))
                        continue
                    elif action_type == "approve":
                        self.log(f"   ✅ Approving creative '{creative_name}'")
                        results.append(self._approved_creative_status(asset))
                        continue

            # Default behavior - auto-approve
            results.append(self._approved_creative_status(asset))

        return results

    def check_media_buy_status(self, media_buy_id: str, today: datetime) -> CheckMediaBuyStatusResponse:
        """Simulates checking the status of a media buy."""
        if media_buy_id not in self._media_buys:
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))

        buy = self._media_buys[media_buy_id]
        start_date = buy["start_time"]
        end_date = buy["end_time"]

        # Ensure consistent timezone handling for comparisons
        # Convert today to match timezone of stored dates or vice versa
        if start_date.tzinfo and not today.tzinfo:
            today = today.replace(tzinfo=UTC)
        elif not start_date.tzinfo and today.tzinfo:
            start_date = start_date.replace(tzinfo=UTC)
            end_date = end_date.replace(tzinfo=UTC)

        if today < start_date:
            status = "pending_start"
        elif today > end_date:
            status = "completed"
        else:
            status = "delivering"

        return CheckMediaBuyStatusResponse(media_buy_id=media_buy_id, status=status)

    def report_simulation(
        self, placed: Placement, period: ReportingPeriod, delivery_inputs: MediaBuyDeliveryInputs | None
    ) -> AdapterGetMediaBuyDeliveryResponse:
        buy = self.known_simulation_buy(placed)
        pacing = self._simulation_report_buy(placed.media_buy_id, delivery_inputs, buy)
        return self._measure_delivery(placed.order_id, period, datetime.now(UTC), delivery_inputs, pacing)

    def report_stored_simulation(
        self,
        media_buy_id: str,
        period: ReportingPeriod,
        today: datetime,
        delivery_inputs: MediaBuyDeliveryInputs | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        buy = self._media_buys.get(media_buy_id)
        if buy is not None and buy.get("owner") != self._simulation_owner:
            buy = None
        pacing = self._simulation_report_buy(media_buy_id, delivery_inputs, buy)
        return self._measure_delivery(media_buy_id, period, today, delivery_inputs, pacing)

    def _simulation_report_buy(
        self, media_buy_id: str, delivery_inputs: MediaBuyDeliveryInputs | None, buy: dict[str, Any] | None
    ) -> dict[str, Any]:
        if delivery_inputs is None:
            raise AdCPConfigurationError(field="delivery_inputs")
        stored = delivery_inputs.stored_simulation
        if stored is not None and (
            (stored.tenant_id, stored.principal_id, stored.account_id) != self._simulation_owner
            or stored.media_buy_id != media_buy_id
        ):
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))
        if buy is not None:
            return buy
        if stored is None:
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))
        budget = stored.budget
        if budget is None and stored.packages and all(package.budget is not None for package in stored.packages):
            budget = sum((Decimal(str(package.budget)) for package in stored.packages), Decimal(0))
        if delivery_inputs.simulated_response is None and budget is None:
            raise AdCPConfigurationError(field="budget")
        return {"total_budget": budget, "start_time": stored.start, "end_time": stored.end, "packages": stored.packages}

    def get_media_buy_delivery(
        self,
        media_buy_id: str,
        date_range: ReportingPeriod,
        today: datetime,
        *,
        delivery_inputs: MediaBuyDeliveryInputs | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        return self._measure_delivery(
            media_buy_id, date_range, today, delivery_inputs, self._media_buys.get(media_buy_id)
        )

    def _measure_delivery(
        self,
        media_buy_id: str,
        date_range: ReportingPeriod,
        today: datetime,
        delivery_inputs: MediaBuyDeliveryInputs | None,
        buy: dict[str, Any] | None,
    ) -> AdapterGetMediaBuyDeliveryResponse:
        """Measure the caller's saved flight or the simulator's booked order without mutating either."""
        self.log(
            f"[bold]MockAdServer.get_media_buy_delivery[/bold] for principal '{self.principal.name}' and media buy '{media_buy_id}'",
        )
        self.log(f"Reporting date: {today}")

        # Server-side delivery seeding (#1418): if the live server has a seeded
        # row for this (tenant, media_buy), return it verbatim. This lets the
        # e2e harness set exact delivery numbers by writing a DB row instead of
        # patching an in-process MagicMock. Absent a row, behavior is unchanged.
        seeded = delivery_inputs.simulated_response if delivery_inputs is not None else None
        if seeded is not None:
            return seeded

        self.log(f"Retrieving delivery data for campaign {media_buy_id}")

        # Get the media buy details
        if buy is not None:
            total_budget = float(buy["total_budget"])
            start_time = buy["start_time"]
            end_time = buy["end_time"]

            # Load test scenario if present (stored as dict from creation)
            from src.adapters.test_scenario_parser import ScenarioSpec

            test_scenario_data = buy.get("test_scenario")
            test_scenario = None
            if test_scenario_data:
                # Reconstruct ScenarioSpec from stored dict
                test_scenario = ScenarioSpec(**test_scenario_data)

            # Ensure consistent timezone handling for arithmetic operations
            # Convert today to match timezone of stored dates or vice versa
            if start_time.tzinfo and not today.tzinfo:
                today = today.replace(tzinfo=UTC)
            elif not start_time.tzinfo and today.tzinfo:
                start_time = start_time.replace(tzinfo=UTC)
                end_time = end_time.replace(tzinfo=UTC)

            # Calculate campaign progress
            campaign_duration = (end_time - start_time).total_seconds() / 86400  # days
            elapsed_duration = (today - start_time).total_seconds() / 86400  # days
            current_day = int(elapsed_duration) + 1  # Day 1, 2, 3, etc.

            # Check for test scenario outage simulation
            if test_scenario and test_scenario.simulate_outage:
                self.log(f"🚨 Test Scenario: Simulating platform outage on day {current_day}")
                # The simulated day is in the log line above. It is mock-harness state,
                # not something a buyer can act on, and nothing reads it off the
                # envelope -- so it does not earn a field on the shared adapter shape.
                raise AdCPServiceUnavailableError()

            if elapsed_duration <= 0:
                # Campaign hasn't started
                impressions = 0
                spend = 0.0
            elif elapsed_duration >= campaign_duration:
                # Campaign completed - deliver full budget with some variance
                spend = total_budget * random.uniform(0.95, 1.05)
                impressions = int(spend / 0.01)  # $10 CPM
            else:
                # Campaign in progress - calculate based on pacing
                progress_ratio = elapsed_duration / campaign_duration
                daily_budget = total_budget / campaign_duration

                # Apply AI test scenario delivery profile if present
                if test_scenario and test_scenario.delivery_profile:
                    delivery_progress = self._calculate_delivery_progress(
                        test_scenario.delivery_profile, current_day, int(campaign_duration)
                    )
                    self.log(
                        f"📋 Test scenario delivery profile '{test_scenario.delivery_profile}': "
                        f"{delivery_progress * 100:.1f}% complete on day {current_day}"
                    )
                    spend = total_budget * delivery_progress
                    impressions = int(spend / 0.01)  # $10 CPM
                    # Skip normal pacing logic
                elif test_scenario and test_scenario.delivery_percentage is not None:
                    # Override with specific percentage
                    delivery_progress = test_scenario.delivery_percentage / 100.0
                    self.log(f"📋 Test scenario delivery override: {test_scenario.delivery_percentage}% complete")
                    spend = total_budget * delivery_progress
                    impressions = int(spend / 0.01)  # $10 CPM
                else:
                    # Normal pacing: daily variance, capped at the total budget
                    daily_variance = random.uniform(0.8, 1.2)
                    spend = min(daily_budget * elapsed_duration * daily_variance, total_budget)
                    impressions = int(spend / 0.01)  # $10 CPM
        else:
            # Fallback for missing media buy
            impressions = random.randint(8000, 12000)
            spend = impressions * 0.01  # $10 CPM

        self.log(f"✓ Retrieved delivery data: {impressions:,} impressions, ${spend:,.2f} spend")

        # Build per-package breakdown if packages are available
        from src.core.schemas import AdapterPackageDelivery

        by_package = []
        if buy is not None:
            packages = buy.get("packages", [])

            if packages:
                # Calculate per-package metrics by dividing total spend/impressions proportionally
                # Use package budget as weight for distribution
                total_package_budget = sum(float(pkg.budget or 0) for pkg in packages)

                for pkg in packages:
                    package_id = pkg.package_id or "unknown"
                    package_budget = float(pkg.budget or 0)

                    if total_package_budget > 0:
                        # Distribute spend/impressions proportionally based on package budget
                        package_spend = spend * (package_budget / total_package_budget)
                        package_impressions = int(impressions * (package_budget / total_package_budget))
                    else:
                        # Equal distribution if no budget info
                        package_spend = spend / len(packages) if packages else spend
                        package_impressions = int(impressions / len(packages) if packages else impressions)

                    simulated_geo, simulated_device_type, simulated_placement = simulate_breakdowns(
                        float(package_impressions), float(package_spend)
                    )

                    by_package.append(
                        AdapterPackageDelivery(
                            package_id=package_id,
                            impressions=package_impressions,
                            spend=package_spend,
                            by_geo=simulated_geo,
                            by_device_type=simulated_device_type,
                            by_placement=simulated_placement,
                        )
                    )

        return AdapterGetMediaBuyDeliveryResponse(
            media_buy_id=media_buy_id,
            reporting_period=date_range,
            totals=DeliveryTotals(
                impressions=impressions, spend=spend, clicks=100, ctr=0.0, completed_views=5000, completion_rate=0.0
            ),
            by_package=by_package,
            currency=delivery_inputs.currency if delivery_inputs is not None else "USD",
        )

    def get_packages_snapshot(
        self,
        package_refs: list[tuple[str, str, str | None]],
        *,
        cached_stats: tuple[CachedLineItemStats, ...],
    ) -> dict[str, dict[str, "Snapshot | None"]]:
        """Return simulated near-real-time delivery snapshots for packages."""
        from datetime import UTC, datetime

        from src.core.schemas import DeliveryStatus, Snapshot

        result: dict[str, dict[str, Snapshot | None]] = {}
        now = datetime.now(UTC)

        for media_buy_id, package_id, _line_item_id in package_refs:
            buy = self._media_buys.get(media_buy_id)
            if not buy:
                result.setdefault(media_buy_id, {})[package_id] = None
                continue

            total_budget = float(buy.get("total_budget", 0))
            start_time = buy.get("start_time", now)
            end_time = buy.get("end_time", now)

            campaign_duration = max((end_time - start_time).total_seconds() / 86400, 1)
            elapsed = (now - start_time).total_seconds() / 86400
            progress = max(0.0, min(elapsed / campaign_duration, 1.0))

            spend = total_budget * progress * random.uniform(0.85, 1.05)
            impressions = spend / 0.01  # $10 CPM

            pacing_index = (progress / max(elapsed / campaign_duration, 0.001)) if elapsed > 0 else 1.0
            pacing_index = round(min(pacing_index, 5.0), 2)

            if elapsed <= 0:
                delivery_status = DeliveryStatus.not_delivering
            elif progress >= 1.0:
                delivery_status = DeliveryStatus.completed
            elif impressions < 100:
                delivery_status = DeliveryStatus.not_delivering
            else:
                delivery_status = DeliveryStatus.delivering

            snapshot = Snapshot(
                as_of=now,
                impressions=impressions,
                spend=spend,
                clicks=impressions * 0.01,
                pacing_index=pacing_index,
                delivery_status=delivery_status,
                staleness_seconds=900,
            )
            result.setdefault(media_buy_id, {})[package_id] = snapshot

        return result

    def update_media_buy(
        self,
        media_buy_id: str,
        action: str,
        package_id: str | None,
        budget: int | float | None,
        today: datetime,
        *,
        packages: Sequence[StoredPackage],
        already_approved: bool = False,
        expected_goal_units: int | None = None,
    ) -> AdapterUpdateResult:
        """Apply the update in the simulated ad server and report the package it changed.

        ``affected_packages`` is a graded field, not bookkeeping: 3.2.1
        ``media-buy/update-media-buy-response.json``
        (``/oneOf/0/properties/affected_packages``) calls it "full Package objects
        showing complete post-update state for each modified package ... a state
        snapshot, not a sparse delta: sellers MUST NOT return package_id-only stubs",
        and permits the empty array only for "campaign-level updates that do not modify
        packages". This method used to return ``[]`` unconditionally — including out of
        the branch that had just rewritten a package's budget.

        The mock's simulated ad server keeps no state of its own, and it writes nothing: the
        update tool records the package's ``budget`` and ``paused`` inside the request's unit
        of work once this call returns, so both roll back with a later refusal. The mock used
        to commit ``paused`` in a session of its own, which survived the refusal of the same
        request (#2647). It reads the package from *packages*, which the tool passes. The two
        package-level actions report that package, and the actions that touch no package
        report the empty array the pin permits, because for them it is true:

        * ``update_package_budget`` — reports that package with the budget it was called
          with and the pause state the seller recorded.
        * ``pause_package`` / ``resume_package`` — report that package with the pause state
          this call applies and the budget the seller recorded.
        * ``pause_media_buy`` / ``resume_media_buy`` — the tool persists the buy's own
          ``is_paused``; no package record changes, so ``[]``. The pin's own worked example
          for a campaign-level ``paused: true`` returns exactly that
          (``update_media_buy.mdx`` § Response Patterns).
        * the order-lifecycle actions (``activate_order``, ``submit_for_approval``,
          ``approve_order``, ``archive_order``) and ``update_package_impressions``, which
          the mock does not model — no package record changes, so ``[]``.
        """
        # The ad server's own record of the call, written before the work can raise, as create's is.
        self.audit_logger.log_operation(
            operation="update_media_buy",
            principal_name=self.principal.name,
            principal_id=self.principal.principal_id,
            adapter_id=self.adapter_principal_id or "unknown",
            success=True,
            details={"media_buy_id": media_buy_id, "action": action, "package_id": package_id},
        )
        # Check DB-driven test_behavior (injected by BDD Given steps for E2E)
        self._raise_injected_failure("fail_on_update", update_action=action)

        reported_budget: float | None
        if action == "update_package_budget" and package_id and budget is not None:
            changed = stored_package(packages, media_buy_id, package_id)
            paused, reported_budget = changed.paused, float(budget)
        elif action in ("pause_package", "resume_package") and package_id:
            changed = stored_package(packages, media_buy_id, package_id)
            paused, reported_budget = action == "pause_package", changed.budget
        else:
            return AdapterUpdateResult(media_buy_id=media_buy_id, affected_packages=[])

        return AdapterUpdateResult(
            media_buy_id=media_buy_id,
            affected_packages=[
                AffectedPackage(
                    package_id=changed.package_id,
                    paused=paused,
                    budget=reported_budget,
                    product_id=changed.product_id,
                )
            ],
        )

    def validate_product_config(self, config: dict[str, Any]) -> tuple[bool, str | None]:
        """Validate mock adapter configuration."""
        errors: list[str] = []

        # Validate ranges
        if config.get("fill_rate", 0) < 0 or config.get("fill_rate", 0) > 100:
            errors.append("Fill rate must be between 0 and 100")

        if config.get("error_rate", 0) < 0 or config.get("error_rate", 0) > 100:
            errors.append("Error rate must be between 0 and 100")

        if config.get("ctr", 0) < 0 or config.get("ctr", 0) > 100:
            errors.append("CTR must be between 0 and 100")

        if config.get("viewability_rate", 0) < 0 or config.get("viewability_rate", 0) > 100:
            errors.append("Viewability rate must be between 0 and 100")

        if config.get("daily_impressions", 0) < 1000:
            errors.append("Daily impressions must be at least 1000")

        if config.get("latency_ms", 0) < 0:
            errors.append("Latency cannot be negative")

        if errors:
            return False, "; ".join(errors)
        return True, None

    def _calculate_delivery_progress(self, profile: str, current_day: int, total_days: int) -> float:
        """Calculate delivery progress based on profile.

        Args:
            profile: Delivery profile ("slow", "fast", "uneven", or "normal")
            current_day: Current day of campaign (1-indexed)
            total_days: Total campaign duration in days

        Returns:
            Progress ratio (0.0 to 1.0)
        """
        if profile == "slow":
            # Slow ramp: 10% day 1, 30% day 3, linear to 100% at end
            if current_day <= 1:
                return 0.1
            elif current_day <= 3:
                return 0.3
            else:
                # Linear from 30% to 100% over remaining days
                days_after_3 = current_day - 3
                remaining_days = total_days - 3
                if remaining_days <= 0:
                    return 1.0
                return 0.3 + (days_after_3 / remaining_days) * 0.7

        elif profile == "fast":
            # Fast delivery: 50% day 1, 100% day 2
            if current_day <= 1:
                return 0.5
            else:
                return 1.0

        elif profile == "uneven":
            # Uneven with random spikes
            base_progress = current_day / total_days
            spike = random.uniform(-0.1, 0.2)  # Random variance
            return min(1.0, max(0.0, base_progress + spike))

        else:  # "normal" or unknown
            # Linear pacing
            return min(1.0, current_day / total_days)

    def _start_delivery_simulation(
        self,
        media_buy_id: str,
        tenant_id: str,
        start_time: datetime,
        end_time: datetime,
        total_budget: float,
    ):
        """Start delivery simulation for a media buy.

        Args:
            media_buy_id: Media buy identifier
            tenant_id: Tenant identifier
            start_time: Campaign start datetime
            end_time: Campaign end datetime
            total_budget: Total campaign budget
        """
        # Get delivery simulation config from adapter config
        delivery_sim_config = self.config.get("delivery_simulation", {})

        # Check if delivery simulation is enabled
        if not delivery_sim_config.get("enabled", False):
            self.log("⏭️  Delivery simulation disabled in config")
            return

        # Get simulation parameters
        time_acceleration = delivery_sim_config.get("time_acceleration", 3600)  # Default: 1 sec = 1 hour
        update_interval = delivery_sim_config.get("update_interval_seconds", 1.0)  # Default: 1 second

        self.log(f"🚀 Starting delivery simulation (acceleration: {time_acceleration}x, interval: {update_interval}s)")

        try:
            from src.services.delivery_simulator import delivery_simulator

            delivery_simulator.start_simulation(
                media_buy_id=media_buy_id,
                tenant_id=tenant_id,
                principal_id=self.principal.principal_id,
                start_time=start_time,
                end_time=end_time,
                total_budget=total_budget,
                time_acceleration=time_acceleration,
                update_interval_seconds=update_interval,
            )
        except Exception as e:
            self.log(f"⚠️ Failed to start delivery simulation: {e}")
            # Don't fail the media buy creation if simulation fails
            import traceback

            self.log(f"Traceback: {traceback.format_exc()}")

    async def get_available_inventory(self) -> dict[str, Any]:
        """
        Return mock inventory that simulates a typical publisher's ad server.
        This helps demonstrate the AI configuration capabilities.
        """
        return {
            "placements": [
                {
                    "id": "homepage_top",
                    "name": "Homepage Top Banner",
                    "path": "/",
                    "sizes": ["728x90", "970x250", "970x90"],
                    "position": "above_fold",
                    "typical_cpm": 15.0,
                },
                {
                    "id": "homepage_sidebar",
                    "name": "Homepage Sidebar",
                    "path": "/",
                    "sizes": ["300x250", "300x600"],
                    "position": "right_rail",
                    "typical_cpm": 8.0,
                },
                {
                    "id": "article_inline",
                    "name": "Article Inline",
                    "path": "/article/*",
                    "sizes": ["300x250", "336x280", "728x90"],
                    "position": "in_content",
                    "typical_cpm": 5.0,
                },
                {
                    "id": "article_sidebar_sticky",
                    "name": "Article Sidebar Sticky",
                    "path": "/article/*",
                    "sizes": ["300x250", "300x600"],
                    "position": "sticky_rail",
                    "typical_cpm": 10.0,
                },
                {
                    "id": "category_top",
                    "name": "Category Page Banner",
                    "path": "/category/*",
                    "sizes": ["728x90", "970x90"],
                    "position": "above_fold",
                    "typical_cpm": 12.0,
                },
                {
                    "id": "mobile_interstitial",
                    "name": "Mobile Interstitial",
                    "path": "/*",
                    "sizes": ["320x480", "300x250"],
                    "position": "interstitial",
                    "device": "mobile",
                    "typical_cpm": 20.0,
                },
                {
                    "id": "video_preroll",
                    "name": "Video Pre-roll",
                    "path": "/video/*",
                    "sizes": ["640x360", "640x480"],
                    "position": "preroll",
                    "format": "video",
                    "typical_cpm": 25.0,
                },
            ],
            "ad_units": [
                {
                    "path": "/",
                    "name": "Homepage",
                    "placements": ["homepage_top", "homepage_sidebar"],
                },
                {
                    "path": "/article/*",
                    "name": "Article Pages",
                    "placements": ["article_inline", "article_sidebar_sticky"],
                },
                {
                    "path": "/category/*",
                    "name": "Category Pages",
                    "placements": ["category_top"],
                },
                {
                    "path": "/video/*",
                    "name": "Video Pages",
                    "placements": ["video_preroll"],
                },
                {
                    "path": "/sports",
                    "name": "Sports Section",
                    "placements": ["homepage_top", "article_inline"],
                },
                {
                    "path": "/business",
                    "name": "Business Section",
                    "placements": ["homepage_top", "article_inline"],
                },
                {
                    "path": "/technology",
                    "name": "Tech Section",
                    "placements": [
                        "homepage_top",
                        "article_inline",
                        "article_sidebar_sticky",
                    ],
                },
            ],
            "targeting_options": {
                "geo": {
                    "countries": [
                        "US",
                        "CA",
                        "GB",
                        "AU",
                        "DE",
                        "FR",
                        "IT",
                        "ES",
                        "NL",
                        "SE",
                        "JP",
                        "BR",
                        "MX",
                    ],
                    "us_states": [
                        "CA",
                        "NY",
                        "TX",
                        "FL",
                        "IL",
                        "WA",
                        "MA",
                        "PA",
                        "OH",
                        "GA",
                    ],
                    "us_dmas": [
                        "New York",
                        "Los Angeles",
                        "Chicago",
                        "Philadelphia",
                        "Dallas-Ft. Worth",
                        "San Francisco-Oakland-San Jose",
                    ],
                },
                "device": ["desktop", "mobile", "tablet"],
                "os": ["windows", "macos", "ios", "android", "linux"],
                "browser": ["chrome", "safari", "firefox", "edge", "samsung"],
                "categories": {
                    "iab": ["IAB1", "IAB2", "IAB3", "IAB4", "IAB5"],
                    "custom": [
                        "sports",
                        "business",
                        "technology",
                        "entertainment",
                        "lifestyle",
                        "politics",
                    ],
                },
                "audience": {
                    "demographics": ["18-24", "25-34", "35-44", "45-54", "55+"],
                    "interests": [
                        "sports_enthusiast",
                        "tech_savvy",
                        "luxury_shopper",
                        "travel_lover",
                        "fitness_focused",
                    ],
                    "behavior": ["frequent_buyer", "early_adopter", "price_conscious"],
                },
            },
            "creative_specs": [
                {
                    "type": "display",
                    "sizes": [
                        "300x250",
                        "728x90",
                        "970x250",
                        "300x600",
                        "320x50",
                        "336x280",
                        "970x90",
                    ],
                },
                {
                    "type": "video",
                    "durations": [15, 30, 60],
                    "sizes": ["640x360", "640x480", "1920x1080"],
                },
                {
                    "type": "native",
                    "components": ["title", "description", "image", "cta_button"],
                },
                {"type": "audio", "durations": [15, 30], "formats": ["mp3", "ogg"]},
            ],
            "properties": {
                "monthly_impressions": 50000000,
                "unique_visitors": 10000000,
                "content_categories": [
                    "news",
                    "sports",
                    "business",
                    "technology",
                    "entertainment",
                ],
                "viewability_average": 0.65,
                "premium_inventory_percentage": 0.3,
            },
        }
