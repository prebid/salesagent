"""Product review decisions with real seller collaborators on every transport."""

from __future__ import annotations

from src.core.database.models import (
    AdapterConfig,
    Creative,
    MediaBuy,
    MediaPackage,
    ObjectWorkflowMapping,
    Product,
    WorkflowStep,
)
from tests.harness.create_request import build_create_request, pricing_option_id
from tests.harness.media_buy_create import AccountCreateEnv, _adapter_operation_receipts


class ProductReviewEnv(AccountCreateEnv):
    """A selected Broadstreet connection on a real sandbox account."""

    def product_review_request(
        self, modes: list[str], *, tenant_required: bool, connection_required: bool
    ) -> tuple[dict, list[str]]:
        tenant, _principal = self.setup_default_data()
        tenant.human_review_required = tenant_required
        account = self.setup_default_account()
        account.sandbox = True
        self._write_adapter_config("broadstreet")
        config = self.get_one(AdapterConfig, tenant_id=self.tenant_id)
        assert config is not None
        config.adapter_type = "broadstreet"
        config.config_json = {"network_id": "review-network", "api_key": "review-token"}
        config.mock_manual_approval_required = connection_required
        pairs = []
        product_ids = []
        for index, mode in enumerate(modes):
            product, option = self.setup_product_chain(tenant, product_id=f"review-product-{index}")
            document: dict[str, object] = {"targeted_zone_ids": ["review-zone"]}
            if mode != "default":
                document["automation_mode"] = mode
            product.implementation_config = document
            pairs.append((product.product_id, pricing_option_id(option)))
            product_ids.append(product.product_id)
        self._commit_factory_data()
        request = build_create_request(pairs)
        request["account"] = {"account_id": account.account_id}
        return request, product_ids

    def remove_target_zones(self, product_id: str) -> None:
        product = self.get_one(Product, tenant_id=self.tenant_id, product_id=product_id)
        assert product is not None
        product.implementation_config = {**product.implementation_config, "targeted_zone_ids": []}
        self._commit_factory_data()

    def product_review_effects(self) -> dict:
        """Read fresh committed results, including the live seller's own writes."""
        self.get_session().expire_all()
        buys = self.query(MediaBuy, tenant_id=self.tenant_id)
        return {
            "buys": [(buy.media_buy_id, buy.status) for buy in buys],
            "placements": [
                platform_id
                for buy in buys
                for package in self.query(MediaPackage, media_buy_id=buy.media_buy_id)
                if (platform_id := package.package_config.get("platform_line_item_id"))
            ],
            "bookings": _adapter_operation_receipts(self, "create_media_buy"),
        }

    def product_review_task(self, task_id: str) -> dict:
        self.get_session().expire_all()
        step = self.get_one(WorkflowStep, step_id=task_id)
        assert step is not None
        mapping = self.get_one(ObjectWorkflowMapping, step_id=task_id, object_type="media_buy")
        assert mapping is not None
        return {"status": step.status, "owner": step.owner, "tool": step.tool_name, "buy_id": mapping.object_id}

    def product_review_creative_ids(self) -> list[str]:
        self.get_session().expire_all()
        return sorted(
            creative.creative_id
            for creative in self.query(Creative, tenant_id=self.tenant_id, principal_id=self._principal_id)
        )
