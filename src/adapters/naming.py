"""Pure order-naming intent, resolved by the existing seller AI helper at execution."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, NamedTuple

from adcp.types import BrandReference as LibraryBrandReference
from pydantic import AwareDatetime, BaseModel, ConfigDict

from src.core.adapter_types import BuyToPlace, ProductConfig
from src.core.helpers.brand_key import brand_key_parts
from src.core.utils import naming
from src.services.ai.config import SellerAIConfig


class _NamedProduct(NamedTuple):
    product_id: str


class OrderNameIntent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    template: str | None
    brand: LibraryBrandReference | dict[str, Any] | str | None
    total_budget: Decimal
    media_buy_id: str
    product_ids: tuple[str, ...]
    start_time: AwareDatetime | Literal["asap"]
    end_time: AwareDatetime

    def _products(self) -> tuple[_NamedProduct, ...]:
        return tuple(_NamedProduct(product_id) for product_id in self.product_ids)

    def preview(self) -> str:
        """A deterministic display preview; no model/clock/vendor access."""
        context = naming.order_name_context(
            self,
            self._products(),
            self.start_time,
            self.end_time,
            auto_name=brand_key_parts(self.brand)[0] or "Campaign",
            media_buy_id=self.media_buy_id,
        )
        return naming.apply_naming_template(self.template or naming.DEFAULT_ORDER_NAME_TEMPLATE, context)

    def render(self, tenant_ai_config: SellerAIConfig, now: datetime) -> str:
        return naming.render_order_name(
            self.template,
            self,
            self._products(),
            now if self.start_time == "asap" else self.start_time,
            self.end_time,
            tenant_ai_config=tenant_ai_config,
            media_buy_id=self.media_buy_id,
        )


def order_name_intent[ConfigT: ProductConfig](buy: BuyToPlace[ConfigT], template: str | None) -> OrderNameIntent:
    return OrderNameIntent(
        template=template,
        brand=buy.brand,
        total_budget=buy.total_budget,
        media_buy_id=buy.media_buy_id,
        product_ids=tuple(package.product_id for package in buy.packages),
        start_time=buy.start_time,
        end_time=buy.end_time,
    )
