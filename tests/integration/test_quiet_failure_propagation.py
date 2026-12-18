"""Enrichment service fail-open with exception narrowing.

Product decision (GitHub #1093): Optional enrichment services degrade
gracefully on expected service failures but propagate programming errors
(TypeError, AttributeError) immediately.

    Covers: BR-RULE-079-01

The seller is real: its tenant, its ``adapter_config`` record (which ``get_products`` reads
for each product's adapter defaults, ``adapter_factory.seller_ad_server``) and its priced
product are rows, read through production's own unit of work. Only the enrichment service
each test breaks is replaced.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.factories.product import priced_product
from tests.harness.product import ProductEnv

pytestmark = [pytest.mark.requires_db, pytest.mark.integration]


@pytest.fixture
def env(integration_db):
    """A seller with one priced product ``p1``, its ad-server record, and AI ranking off."""
    with ProductEnv(tenant_id="quiet-failure", principal_id="user-1") as env:
        tenant, _principal = env.setup_default_data()
        priced_product(tenant, product_id="p1")
        env.set_ranking_disabled()
        yield env


def _returned_ids(response) -> list[str]:
    return [product.product_id for product in response.products]


class TestDynamicVariantsExceptionPropagation:
    """Dynamic variant generation fail-open.

    Covers: UC-001-MAIN-41
    """

    @pytest.mark.asyncio
    async def test_type_error_propagates(self, env):
        """TypeError (bug) propagates, not swallowed.

        Covers: UC-001-MAIN-41
        """
        env.mock["dynamic_variants"].side_effect = TypeError("NoneType has no attribute 'product_id'")

        with pytest.raises(TypeError, match="NoneType"):
            await env.call_impl(brief="test brief")

    @pytest.mark.asyncio
    async def test_runtime_error_is_graceful(self, env):
        """RuntimeError (service failure) degrades gracefully.

        Covers: UC-001-MAIN-41
        """
        env.mock["dynamic_variants"].side_effect = RuntimeError("Connection refused")

        response = await env.call_impl(brief="test brief")

        # The static product is still returned despite the variant failure.
        assert _returned_ids(response) == ["p1"]


class TestDynamicPricingExceptionPropagation:
    """Dynamic pricing enrichment fail-open.

    Covers: UC-001-MAIN-42
    """

    @pytest.mark.asyncio
    async def test_type_error_propagates(self, env):
        """TypeError (bug) propagates, not swallowed.

        Covers: UC-001-MAIN-42
        """
        pricing = MagicMock()
        pricing.return_value.enrich_products_with_pricing.side_effect = TypeError(
            "'NoneType' object is not subscriptable"
        )

        with patch("src.services.dynamic_pricing_service.DynamicPricingService", pricing):
            with pytest.raises(TypeError, match="not subscriptable"):
                await env.call_impl(brief="test brief")

    @pytest.mark.asyncio
    async def test_runtime_error_is_graceful(self, env):
        """RuntimeError (service failure) degrades gracefully — products returned without pricing enrichment.

        Covers: UC-001-MAIN-42
        GH #1078 H4 — symmetric test for the degradation path.
        """
        pricing = MagicMock()
        pricing.return_value.enrich_products_with_pricing.side_effect = RuntimeError("Connection refused")

        with patch("src.services.dynamic_pricing_service.DynamicPricingService", pricing):
            response = await env.call_impl(brief="test brief")

        # The static product is still returned despite the pricing failure.
        assert _returned_ids(response) == ["p1"]


class TestAIRankingExceptionPropagation:
    """AI ranking fail-open (obligation already existed).

    Covers: UC-001-MAIN-32
    """

    @pytest.mark.asyncio
    async def test_type_error_propagates(self, env):
        """TypeError (bug) propagates even though service failures degrade.

        Covers: UC-001-MAIN-32
        """
        # A tenant with a ranking prompt and a model to run it on reaches the ranking step.
        env.configure_tenant_field("product_ranking_prompt", "Rank by relevance")
        factory = MagicMock()
        factory.build.return_value = MagicMock()
        env.mock["ranking_factory"].return_value = factory

        with (
            patch("src.services.ai.agents.ranking_agent.create_ranking_agent", return_value=MagicMock()),
            patch(
                "src.services.ai.agents.ranking_agent.rank_products_async",
                new_callable=AsyncMock,
                side_effect=TypeError("unexpected keyword argument 'products'"),
            ),
        ):
            with pytest.raises(TypeError, match="unexpected keyword"):
                await env.call_impl(brief="video ads")
