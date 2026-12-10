"""Real collaborators for the internal planner API, before its wire cutover."""

from datetime import UTC, datetime
from typing import Literal

from src.adapters.base import (
    AdapterCreateRequest,
    AdapterCreateResult,
    LegacyAdServerAdapter,
    _legacy_packages,
    _legacy_pricing_info,
)
from src.adapters.mock_ad_server import MockAdServer
from src.core.adapter_types import BuyToPlace, ConnectionConfig, NoProductConfig
from src.core.database.models import MediaBuy, MediaPackage
from src.core.tenant_context import TenantContext
from tests.factories import PrincipalFactory
from tests.factories.adapter import BuyToPlaceFactory
from tests.factories.mint import mint_id
from tests.harness._base import BareIntegrationEnv


class PlanIntegrationEnv(BareIntegrationEnv):
    """Use actual PostgreSQL, identities, adapters, audit and workflow storage."""

    def __init__(self) -> None:
        super().__init__(tenant_id=mint_id("tenant"), principal_id=mint_id("principal"))
        self.buy_id = mint_id("mb")
        self.connection_id = mint_id("connection")

    def setup_adapter(
        self,
        adapter_class: type[LegacyAdServerAdapter[NoProductConfig]],
        config: ConnectionConfig,
        *,
        mode: Literal["immediate", "sync", "async"] = "immediate",
        delay_ms: int = 0,
    ) -> LegacyAdServerAdapter[NoProductConfig]:
        tenant, principal = self.setup_default_data(ad_server=adapter_class.key, human_review_required=False)
        account = self.setup_default_account()
        mapping: dict = {"advertiser_id": account.account_id}
        if mode != "immediate":
            mapping["hitl_config"] = {
                "enabled": True,
                "mode": mode,
                "sync_settings": {"delay_ms": delay_ms, "streaming_updates": False},
                "async_settings": {"auto_complete": False},
            }
        principal.platform_mappings = {adapter_class.key: mapping}
        self.get_session()  # Commit factory/configuration facts before resolving the caller.
        tenant_context = TenantContext.load(tenant.tenant_id)
        assert tenant_context is not None
        identity = PrincipalFactory.make_identity(
            tenant_id=tenant.tenant_id,
            principal_id=principal.principal_id,
            tenant=tenant_context,
            platform_mappings=principal.platform_mappings,
        )
        self.advertiser_id = account.account_id
        # Only this tenant's deterministic order is removed; never reset shared Mock state.
        self._guard("planner mock order", lambda: MockAdServer._media_buys.pop(self.mock_order_id, None))
        return adapter_class.from_connection_config(config, identity=identity, advertiser_id=account.account_id)

    @property
    def mock_order_id(self) -> str:
        return f"buy_{self.tenant_id}"

    def buy(self, **overrides: object) -> BuyToPlace[NoProductConfig]:
        return BuyToPlaceFactory.build(
            media_buy_id=self.buy_id,
            connection_id=self.connection_id,
            advertiser_id=self.advertiser_id,
            po_number=self.tenant_id,
            **overrides,
        )

    def state(self) -> tuple:
        """Read durable effects and this buy's actual simulator record, without replacing code."""
        self.get_session().expire_all()
        return (
            tuple(sorted(row.media_buy_id for row in self.query(MediaBuy, tenant_id=self.tenant_id))),
            tuple(sorted(row.package_id for row in self.query(MediaPackage, media_buy_id=self.buy_id))),
            tuple(sorted(row.step_id for row in self.get_workflow_steps())),
            tuple(sorted(row.log_id for row in self.get_audit_logs())),
            self.mock_order_id in MockAdServer._media_buys,
        )

    def create_legacy(
        self, adapter: LegacyAdServerAdapter[NoProductConfig], buy: BuyToPlace[NoProductConfig]
    ) -> AdapterCreateResult:
        """Call the existing execution API with its real bridge projections."""
        start = datetime.now(UTC) if buy.start_time == "asap" else buy.start_time
        return adapter.create_media_buy(
            AdapterCreateRequest.model_validate(buy, from_attributes=True),
            _legacy_packages(buy),
            start,
            buy.end_time,
            _legacy_pricing_info(buy),
            creatives_by_package={package.package_id: package.creatives for package in buy.packages},
        )
