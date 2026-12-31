"""Integration tests for dynamic product variant generation.

Tests the full pipeline: DB templates → mock signals agent → variant generation.
Only the signals agent registry is mocked — all DB operations, activation key
parsing, variant ID generation, and template expansion use real code paths.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import Product, Tenant
from src.services.dynamic_products import (
    archive_expired_variants,
    generate_variant_id,
    generate_variants_for_brief,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

OUR_AGENT_URL = "https://sales.example.com"


def _get_variants(tenant_id: str) -> list[Product]:
    """Read all dynamic variants from DB (fresh session, not detached)."""
    from sqlalchemy import select

    with get_db_session() as session:
        return list(session.scalars(select(Product).filter_by(tenant_id=tenant_id, is_dynamic_variant=True)).all())


def _ensure_tenant(tenant_id: str) -> None:
    """Create a tenant in the DB if it doesn't exist."""
    from sqlalchemy import select

    from tests.utils.database_helpers import vhost_for

    with get_db_session() as session:
        existing = session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not existing:
            # Required (NOT NULL) and UNIQUE. Nothing routes to this host; it exists to satisfy the column.
            session.add(
                Tenant(
                    tenant_id=tenant_id,
                    name=f"Test {tenant_id}",
                    subdomain=tenant_id,
                    virtual_host=vhost_for(tenant_id),
                    ad_server="mock",
                )
            )
            session.commit()


def _make_signal(
    segment_id: str = "seg_001",
    name: str = "Auto Intenders",
    description: str = "Users researching vehicles",
    data_provider: str = "Oracle Data Cloud",
    coverage_percentage: int = 85,
    agent_url: str = OUR_AGENT_URL,
    is_live: bool = True,
    key_type: str = "key_value",
    key: str = "11001",
    value: str = "auto_intender_123",
) -> dict:
    """Build a realistic signal dict matching the structure from signals agents."""
    activation_key: dict = {"type": key_type}
    if key_type == "key_value":
        activation_key["key"] = key
        activation_key["value"] = value
    elif key_type == "segment_id":
        activation_key["segment_id"] = value

    return {
        "signal_agent_segment_id": segment_id,
        "name": name,
        "description": description,
        "data_provider": data_provider,
        "coverage_percentage": coverage_percentage,
        "deployments": [
            {
                "destination": {"agent_url": agent_url},
                "is_live": is_live,
                "activation_key": activation_key,
            }
        ],
    }


_UNSET = object()


def _create_dynamic_template(
    tenant_id: str,
    product_id: str = "tmpl_001",
    name: str = "Display Template",
    signals_agent_ids: list[str] | None | object = _UNSET,
    max_signals: int = 5,
    countries: list[str] | None = None,
    variant_name_template: str | None = None,
    variant_description_template: str | None = None,
    variant_ttl_days: int | None = None,
) -> Product:
    """Create a dynamic product template in the DB."""
    if signals_agent_ids is _UNSET:
        signals_agent_ids = ["sig_agent_1"]
    if countries is None:
        countries = ["US"]

    with get_db_session() as session:
        template = Product(
            tenant_id=tenant_id,
            product_id=product_id,
            name=name,
            description=f"Dynamic template for {name}",
            format_ids=[{"agent_url": "https://creative.example.com", "id": "display_300x250"}],
            targeting_template={"geo": ["US"]},
            delivery_type="standard",
            publisher_selections=whole_publisher_selections(session, tenant_id),
            is_dynamic=True,
            signals_agent_ids=signals_agent_ids,
            max_signals=max_signals,
            countries=countries,
            variant_name_template=variant_name_template,
            variant_description_template=variant_description_template,
            variant_ttl_days=variant_ttl_days,
        )
        session.add(template)
        session.commit()
    return template


# ---------------------------------------------------------------------------
# generate_variants_for_brief — integration tests
# ---------------------------------------------------------------------------


class TestGenerateVariantsForBrief:
    """End-to-end tests for generate_variants_for_brief with mock registry."""

    def test_no_templates_returns_empty(self, integration_db):
        """No dynamic templates in DB → returns []."""
        _ensure_tenant("test_tenant")

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            mock_get.return_value = registry
            result = asyncio.run(generate_variants_for_brief("test_tenant", "display ads", OUR_AGENT_URL))

        assert result == []
        registry.get_signals.assert_not_called()

    def test_templates_with_signals_generates_variants(self, integration_db):
        """Templates + signals → variants with correct fields."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", product_id="tmpl_001")

        signals = [
            _make_signal(segment_id="seg_001", name="Auto Intenders", value="auto_123"),
            _make_signal(segment_id="seg_002", name="Sports Fans", value="sports_456"),
        ]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "targeting brief", OUR_AGENT_URL))

        assert len(result) == 2

        # Verify persisted variants in DB (result objects are detached from session)
        from sqlalchemy import select

        with get_db_session() as session:
            variants = session.scalars(
                select(Product).filter_by(tenant_id="test_tenant", is_dynamic_variant=True)
            ).all()
            assert len(variants) == 2
            for variant in variants:
                assert variant.is_dynamic_variant is True
                assert variant.is_dynamic is False
                assert variant.parent_product_id == "tmpl_001"
                assert variant.activation_key is not None
                assert variant.signal_metadata is not None
                assert variant.tenant_id == "test_tenant"

    def test_signals_agent_returns_empty(self, integration_db):
        """Signals agent returns empty list → no variants generated."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=[])
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert result == []

    def test_signals_agent_exception_returns_empty(self, integration_db):
        """Signals agent raises exception → caught, returns []."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(side_effect=RuntimeError("Connection failed"))
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert result == []

    def test_max_signals_limits_variants(self, integration_db):
        """max_signals=2 limits variant generation to 2 signals."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", max_signals=2)

        signals = [_make_signal(segment_id=f"seg_{i}", name=f"Signal {i}", value=f"val_{i}") for i in range(5)]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 2

    def test_multiple_templates(self, integration_db):
        """Multiple templates × signals → variants from each template."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", product_id="tmpl_A", name="Template A")
        _create_dynamic_template("test_tenant", product_id="tmpl_B", name="Template B")

        signals = [_make_signal(segment_id="seg_001", value="val_001")]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 2
        variants = _get_variants("test_tenant")
        parent_ids = {v.parent_product_id for v in variants}
        assert parent_ids == {"tmpl_A", "tmpl_B"}

    def test_variant_id_is_deterministic(self, integration_db):
        """Same template + signal → same variant ID across calls."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        signals = [_make_signal()]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result1 = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        # Second call — same signal, should reuse existing variant
        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result2 = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result1) == 1
        assert len(result2) == 1
        # Both calls produce same variant — verify via DB
        variants = _get_variants("test_tenant")
        assert len(variants) == 1  # Only one variant, reused

    def test_existing_variant_updated_not_duplicated(self, integration_db):
        """Second call with same signal updates existing variant, doesn't create duplicate."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        signals = [_make_signal()]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))
            result2 = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        # Should be the same variant (updated, not new)
        assert len(result2) == 1

        # Verify only one variant in DB
        from sqlalchemy import select

        with get_db_session() as session:
            stmt = select(Product).filter_by(tenant_id="test_tenant", is_dynamic_variant=True)
            all_variants = session.scalars(stmt).all()
        assert len(all_variants) == 1

    def test_variant_has_signal_metadata(self, integration_db):
        """Variant stores signal metadata for traceability."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        signals = [
            _make_signal(
                segment_id="seg_meta",
                name="Metadata Signal",
                description="Signal with metadata",
                data_provider="Test Provider",
                coverage_percentage=92,
            )
        ]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 1
        variants = _get_variants("test_tenant")
        meta = variants[0].signal_metadata
        assert meta["signal_agent_segment_id"] == "seg_meta"
        assert meta["name"] == "Metadata Signal"
        assert meta["data_provider"] == "Test Provider"
        assert meta["coverage_percentage"] == 92

    def test_variant_name_customized(self, integration_db):
        """Variant name includes signal name by default."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", name="Display Banner")

        signals = [_make_signal(name="Sports Fans")]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 1
        variants = _get_variants("test_tenant")
        assert "Sports Fans" in variants[0].name
        assert "Display Banner" in variants[0].name

    def test_variant_name_template_macro(self, integration_db):
        """Custom variant_name_template with macros is expanded."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template(
            "test_tenant",
            name="Banner",
            variant_name_template="{{name}} ({{signal.name}})",
        )

        signals = [_make_signal(name="Auto Intenders")]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 1
        variants = _get_variants("test_tenant")
        assert variants[0].name == "Banner (Auto Intenders)"

    def test_signal_without_matching_deployment_skipped(self, integration_db):
        """Signal with no live deployment matching our URL is skipped."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant")

        signals = [_make_signal(is_live=False)]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert result == []

    def test_variant_has_expiration(self, integration_db):
        """Variant has expires_at set based on template TTL."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", variant_ttl_days=14)

        signals = [_make_signal()]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        assert len(result) == 1
        variants = _get_variants("test_tenant")
        assert variants[0].expires_at is not None
        # Should expire roughly 14 days from now
        expected_min = datetime.now(UTC) + timedelta(days=13)
        expected_max = datetime.now(UTC) + timedelta(days=15)
        assert expected_min < variants[0].expires_at < expected_max

    def test_template_without_signals_agent_ids_skipped(self, integration_db):
        """Template with signals_agent_ids=[] (empty list) is skipped."""
        _ensure_tenant("test_tenant")
        _create_dynamic_template("test_tenant", signals_agent_ids=[])

        signals = [_make_signal()]

        with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
            registry = AsyncMock()
            registry.get_signals = AsyncMock(return_value=signals)
            mock_get.return_value = registry

            result = asyncio.run(generate_variants_for_brief("test_tenant", "brief", OUR_AGENT_URL))

        # Empty signals_agent_ids → skipped in the template loop
        assert result == []

    def test_template_with_all_agents_generates_variants(self, integration_db):
        """signals_agent_ids=None (the default All Agents choice) still generates variants."""
        from decimal import Decimal

        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-all-agents"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1"):
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_001",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=None,
                max_signals=5,
            )
            PricingOptionFactory(
                product=template,
                pricing_model="cpm",
                currency="USD",
                is_fixed=True,
                rate=Decimal("12.50"),
            )
            signals = [_make_signal()]

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=signals)
                mock_get.return_value = registry

                result = asyncio.run(generate_variants_for_brief(tenant_id, "brief", OUR_AGENT_URL))

        assert len(result) == 1
        assert result[0].startswith("tmpl_001__variant_")

    def test_max_signals_ignores_ineligible_signals(self, integration_db):
        """Signals that cannot target this tenant do not consume the max_signals allowance."""
        from decimal import Decimal

        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-max-signals-eligible"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1"):
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_001",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=None,
                max_signals=1,
            )
            PricingOptionFactory(
                product=template,
                pricing_model="cpm",
                currency="USD",
                is_fixed=True,
                rate=Decimal("12.50"),
            )
            unmapped_signal = _make_signal(segment_id="seg_unmapped", key="named_key_not_in_mapping", value="val_0")
            targetable_signal = _make_signal(segment_id="seg_targetable", value="val_1")
            signals = [unmapped_signal, targetable_signal]

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=signals)
                mock_get.return_value = registry

                result = asyncio.run(generate_variants_for_brief(tenant_id, "brief", OUR_AGENT_URL))

        assert result == [generate_variant_id("tmpl_001", targetable_signal["deployments"][0]["activation_key"])]

    @pytest.mark.asyncio
    async def test_variant_preserves_template_channels_in_channel_filter(self, integration_db):
        """A variant copies its template's declared channels and is filtered by them."""
        from decimal import Decimal

        from tests.factories import AdapterConfigFactory, PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2993-channels"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2993_channels",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=None,
                max_signals=5,
                channels=["ctv"],
                implementation_config={"targeted_ad_unit_ids": ["111"]},
            )
            PricingOptionFactory(
                product=template,
                pricing_model="cpm",
                currency="USD",
                is_fixed=True,
                rate=Decimal("12.50"),
            )
            signal = _make_signal(
                segment_id="seg_2993_channels",
                key="interest",
                value="sports",
                agent_url=tenant.agent_url,
            )

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry

                generated = await generate_variants_for_brief(tenant_id, "brief", tenant.agent_url)

            assert len(generated) == 1
            env.mock["dynamic_variants"].return_value = []
            display = await env.call_impl(brief="test brief", filters={"channels": ["display"]})
            ctv = await env.call_impl(brief="test brief", filters={"channels": ["ctv"]})

        assert generated[0] not in [product.product_id for product in display.products]
        assert generated[0] in [product.product_id for product in ctv.products]


# ---------------------------------------------------------------------------
# archive_expired_variants
# ---------------------------------------------------------------------------


class TestArchiveExpiredVariants:
    """Tests for archive_expired_variants()."""

    def test_expired_variants_archived(self, integration_db):
        """Expired variants get archived_at set."""
        _ensure_tenant("test_tenant")

        with get_db_session() as session:
            variant = Product(
                tenant_id="test_tenant",
                product_id="variant_expired",
                name="Expired Variant",
                format_ids=[],
                targeting_template={},
                delivery_type="standard",
                publisher_selections=whole_publisher_selections(session, "test_tenant"),
                is_dynamic_variant=True,
                parent_product_id="tmpl_001",
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
            session.add(variant)
            session.commit()

        count = archive_expired_variants("test_tenant")
        assert count == 1

        with get_db_session() as session:
            from sqlalchemy import select

            archived = session.scalars(select(Product).filter_by(product_id="variant_expired")).first()
            assert archived.archived_at is not None

    def test_non_expired_variants_untouched(self, integration_db):
        """Non-expired variants are not archived."""
        _ensure_tenant("test_tenant")

        with get_db_session() as session:
            variant = Product(
                tenant_id="test_tenant",
                product_id="variant_active",
                name="Active Variant",
                format_ids=[],
                targeting_template={},
                delivery_type="standard",
                publisher_selections=whole_publisher_selections(session, "test_tenant"),
                is_dynamic_variant=True,
                parent_product_id="tmpl_001",
                expires_at=datetime.now(UTC) + timedelta(days=10),
            )
            session.add(variant)
            session.commit()

        count = archive_expired_variants("test_tenant")
        assert count == 0

    def test_already_archived_not_rearchived(self, integration_db):
        """Already-archived variants are not re-archived."""
        _ensure_tenant("test_tenant")

        with get_db_session() as session:
            variant = Product(
                tenant_id="test_tenant",
                product_id="variant_already_archived",
                name="Already Archived",
                format_ids=[],
                targeting_template={},
                delivery_type="standard",
                publisher_selections=whole_publisher_selections(session, "test_tenant"),
                is_dynamic_variant=True,
                parent_product_id="tmpl_001",
                expires_at=datetime.now(UTC) - timedelta(days=5),
                archived_at=datetime.now(UTC) - timedelta(days=1),
            )
            session.add(variant)
            session.commit()

        count = archive_expired_variants("test_tenant")
        assert count == 0

    def test_tenant_filter_scoping(self, integration_db):
        """archive_expired_variants only affects specified tenant."""
        _ensure_tenant("tenant_a")
        _ensure_tenant("tenant_b")

        with get_db_session() as session:
            for tid in ["tenant_a", "tenant_b"]:
                variant = Product(
                    tenant_id=tid,
                    product_id=f"variant_expired_{tid}",
                    name=f"Expired in {tid}",
                    format_ids=[],
                    targeting_template={},
                    delivery_type="standard",
                    publisher_selections=whole_publisher_selections(session, tid),
                    is_dynamic_variant=True,
                    parent_product_id="tmpl_001",
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                )
                session.add(variant)
            session.commit()

        count = archive_expired_variants("tenant_a")
        assert count == 1

        # tenant_b variant should still be unarchived
        with get_db_session() as session:
            from sqlalchemy import select

            b_variant = session.scalars(select(Product).filter_by(product_id="variant_expired_tenant_b")).first()
            assert b_variant.archived_at is None

    def test_no_tenant_archives_all(self, integration_db):
        """archive_expired_variants(tenant_id=None) archives all tenants."""
        _ensure_tenant("tenant_x")
        _ensure_tenant("tenant_y")

        with get_db_session() as session:
            for tid in ["tenant_x", "tenant_y"]:
                variant = Product(
                    tenant_id=tid,
                    product_id=f"variant_all_{tid}",
                    name=f"Expired in {tid}",
                    format_ids=[],
                    targeting_template={},
                    delivery_type="standard",
                    publisher_selections=whole_publisher_selections(session, tid),
                    is_dynamic_variant=True,
                    parent_product_id="tmpl_001",
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                )
                session.add(variant)
            session.commit()

        count = archive_expired_variants(tenant_id=None)
        assert count == 2


class TestDynamicVariantPricingAndResponse:
    """Regression tests for #2291: dynamic variants in get_products.

    The generator used to hand detached, expired ORM rows to get_products, which
    raised DetachedInstanceError on the first attribute read, and a new variant
    had no PricingOption rows so conversion failed even when attached.
    """

    def test_generate_returns_ids_and_copies_template_pricing(self, integration_db):
        from decimal import Decimal

        from src.core.database.repositories.uow import ProductUoW
        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-pricing"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2291",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
            )
            PricingOptionFactory(
                product=template,
                pricing_model="cpm",
                currency="USD",
                is_fixed=True,
                rate=Decimal("12.50"),
            )
            signal = _make_signal(
                segment_id="seg_2291", name="Auto Intenders", value="auto_2291", agent_url=tenant.agent_url
            )
            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry

                result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

            # IDs, not detached rows: the caller re-reads them inside its own UoW.
            assert len(result) == 1
            assert isinstance(result[0], str)

            with ProductUoW(tenant_id) as uow:
                variant = uow.products.get_by_id_with_pricing(result[0])
                assert variant is not None
                assert variant.is_dynamic_variant is True
                assert len(variant.pricing_options) == 1
                option = variant.pricing_options[0]
                assert option.pricing_option_id == "cpm_usd_fixed"
                assert option.pricing_model == "cpm"
                assert option.currency == "USD"
                assert option.is_fixed is True
                assert option.rate == Decimal("12.50")

    @pytest.mark.asyncio
    async def test_get_products_serves_dynamic_variant(self, integration_db):
        from tests.factories import PricingOptionFactory, PrincipalFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            PrincipalFactory(tenant=tenant, principal_id="principal-1")
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2291",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
                allowed_principal_ids=None,
            )
            PricingOptionFactory(product=template)
            signal = _make_signal(
                segment_id="seg_2291",
                name="Auto Intenders",
                value="auto_2291",
                agent_url=env.identity.tenant.agent_url,
            )

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry
                env.mock["dynamic_variants"].side_effect = generate_variants_for_brief

                response = await env.call_impl(brief="test brief")

        variant_id = generate_variant_id("tmpl_2291", signal["deployments"][0]["activation_key"])
        variant = next((p for p in response.products if p.product_id == variant_id), None)
        assert variant is not None
        assert variant.pricing_options
        assert variant.pricing_options[0].pricing_option_id == "cpm_usd_fixed"

    @pytest.mark.asyncio
    async def test_get_products_merges_refreshed_variant_once(self, integration_db):
        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-merge"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2291",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
            )
            PricingOptionFactory(product=template)
            signal = _make_signal(segment_id="seg_2291", value="auto_2291", agent_url=env.identity.tenant.agent_url)
            variant_id = generate_variant_id("tmpl_2291", signal["deployments"][0]["activation_key"])

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry
                env.mock["dynamic_variants"].side_effect = generate_variants_for_brief

                first = await env.call_impl(brief="test brief")
                second = await env.call_impl(brief="test brief")

        for response in (first, second):
            ids = [product.product_id for product in response.products]
            assert ids.count(variant_id) == 1, f"variant listed {ids.count(variant_id)} times: {ids}"

    @pytest.mark.asyncio
    async def test_get_products_hides_variant_of_restricted_template(self, integration_db):
        from src.core.database.repositories.uow import ProductUoW
        from tests.factories import PricingOptionFactory, PrincipalFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-acl"
        signal = _make_signal(segment_id="seg_2291", value="auto_2291")
        variant_id = generate_variant_id("tmpl_2291", signal["deployments"][0]["activation_key"])

        with ProductEnv(tenant_id=tenant_id, principal_id="principal-b") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            PrincipalFactory(tenant=tenant, principal_id="principal-a")
            PrincipalFactory(tenant=tenant, principal_id="principal-b")
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2291",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
                allowed_principal_ids=["principal-a"],
            )
            PricingOptionFactory(product=template)
            signal["deployments"][0]["destination"]["agent_url"] = env.identity.tenant.agent_url

            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry
                env.mock["dynamic_variants"].side_effect = generate_variants_for_brief

                hidden = await env.call_impl(brief="test brief")

            hidden_ids = [product.product_id for product in hidden.products]
            assert variant_id not in hidden_ids
            assert "tmpl_2291" not in hidden_ids

            with ProductUoW(tenant_id) as uow:
                variant = uow.products.get_by_id_with_pricing(variant_id)
                assert variant is not None
                assert variant.allowed_principal_ids == ["principal-a"]

        with ProductEnv(tenant_id=tenant_id, principal_id="principal-a") as env:
            env.setup_party(tenant_id, "principal-a")
            with patch("src.services.dynamic_products.get_signals_agent_registry") as mock_get:
                registry = AsyncMock()
                registry.get_signals = AsyncMock(return_value=[signal])
                mock_get.return_value = registry
                env.mock["dynamic_variants"].side_effect = generate_variants_for_brief

                allowed = await env.call_impl(brief="test brief")

        allowed_ids = [product.product_id for product in allowed.products]
        assert variant_id in allowed_ids
        served = next(product for product in allowed.products if product.product_id == variant_id)
        assert served.pricing_options and served.pricing_options[0].pricing_option_id == "cpm_usd_fixed"

    @pytest.mark.asyncio
    async def test_get_products_repairs_legacy_unpriced_variant_first(self, integration_db):
        from tests.factories import AdapterConfigFactory, PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2291-legacy"
        variant_id = "tmpl_2291__variant_legacy"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2291",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
            )
            PricingOptionFactory(product=template)
            # An upgraded tenant's pre-#2291 variant: no pricing rows at all.
            ProductFactory(
                tenant=tenant,
                product_id=variant_id,
                is_dynamic=False,
                is_dynamic_variant=True,
                parent_product_id="tmpl_2291",
                activation_key={"type": "key_value", "key": "interest", "value": "sports"},
                allowed_principal_ids=None,
            )

            response = await env.call_impl(brief="test brief")

        served = next((product for product in response.products if product.product_id == variant_id), None)
        assert served is not None
        assert served.pricing_options and served.pricing_options[0].pricing_option_id == "cpm_usd_fixed"

    def test_real_registry_session_close_keeps_profile_and_publisher_template_graph(self, factory_session):
        """The real registry closes the scoped session before variants are built (#2291).

        A template linked to a profile whose canonical declaration comes from a publisher's
        catalog needs ``inventory_profile`` and ``tenant.publishers[].format_options`` loaded
        before that close, or ``template.format_contract`` raises DetachedInstanceError.
        """
        from src.core.database.repositories.uow import ProductUoW
        from src.core.signals_agent_registry import SignalsAgentRegistry
        from tests.factories import (
            InventoryProfileFactory,
            PricingOptionFactory,
            ProductFactory,
            SignalsAgentFactory,
            TenantFactory,
        )
        from tests.factories.publisher import declare_format_options

        tenant_id = "dyn-2291-real-registry"
        domain = "news.psatest.com"
        tenant = TenantFactory(tenant_id=tenant_id, subdomain="dyn-2291-real-registry")
        declare_format_options(
            tenant,
            domain,
            [{"format_option_id": "news_leaderboard", "format_kind": "image", "params": {"width": 728, "height": 90}}],
        )
        selector = [{"publisher_domain": domain, "selection_type": "all"}]
        profile = InventoryProfileFactory(
            tenant=tenant,
            format_ids=None,
            format_options=[{"publisher_domain": domain, "format_option_id": "news_leaderboard"}],
            publisher_properties=selector,
        )
        template = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2291_profile_pub",
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=5,
            inventory_profile_id=profile.id,
            format_ids=None,
            format_options=None,
            properties=selector,
        )
        PricingOptionFactory(product=template)
        SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
        signal = _make_signal(
            segment_id="seg_2291_profile_pub",
            name="Profile Publisher",
            value="pub_2291",
            agent_url=tenant.agent_url,
        )
        real_registry = SignalsAgentRegistry()
        with (
            patch.object(SignalsAgentRegistry, "_fetch_signals_operator", AsyncMock(return_value=[signal])),
            patch("src.services.dynamic_products.get_signals_agent_registry", return_value=real_registry),
        ):
            result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

        assert len(result) == 1
        with ProductUoW(tenant_id) as uow:
            variant = uow.products.get_by_id_with_pricing(result[0])
            assert variant is not None
            assert variant.format_options == [{"publisher_domain": domain, "format_option_id": "news_leaderboard"}]

    def test_profile_inventory_is_copied_to_generated_variant(self, factory_session):
        """A template whose inventory lives only in its profile yields a variant with that inventory (#2291)."""
        from src.core.database.repositories.uow import ProductUoW
        from src.core.signals_agent_registry import SignalsAgentRegistry
        from tests.factories import (
            InventoryProfileFactory,
            PricingOptionFactory,
            ProductFactory,
            SignalsAgentFactory,
            TenantFactory,
        )

        tenant_id = "dyn-2291-profile-inventory"
        tenant = TenantFactory(tenant_id=tenant_id, subdomain="dyn-2291-profile-inventory")
        selector = [{"publisher_domain": "publisher.psatest.com", "selection_type": "all"}]
        profile = InventoryProfileFactory(
            tenant=tenant,
            publisher_properties=selector,
            inventory_config={
                "ad_units": ["111", "222"],
                "placements": ["333"],
                "include_descendants": False,
            },
        )
        template = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2291_profile_inventory",
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=5,
            inventory_profile_id=profile.id,
            implementation_config={"priority": 8},
            properties=selector,
        )
        PricingOptionFactory(product=template)
        SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
        signal = _make_signal(
            segment_id="seg_2291_profile_inventory",
            name="Profile Inventory",
            value="inv_2291",
            agent_url=tenant.agent_url,
        )
        real_registry = SignalsAgentRegistry()
        with (
            patch.object(SignalsAgentRegistry, "_fetch_signals_operator", AsyncMock(return_value=[signal])),
            patch("src.services.dynamic_products.get_signals_agent_registry", return_value=real_registry),
        ):
            result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

        assert len(result) == 1
        with ProductUoW(tenant_id) as uow:
            variant = uow.products.get_by_id_with_pricing(result[0])
            assert variant is not None
            assert variant.inventory_profile_id is None
            assert variant.implementation_config == {
                "priority": 8,
                "targeted_ad_unit_ids": ["111", "222"],
                "targeted_placement_ids": ["333"],
                "include_descendants": False,
                "custom_targeting_keys": {
                    "groups": [{"criteria": [{"keyId": "11001", "values": [{"name": "inv_2291"}], "exclude": False}]}]
                },
            }
            assert variant.effective_implementation_config == variant.implementation_config

    def test_persisted_profile_variant_repair_backfills_inventory(self, factory_session):
        """An upgraded profile-backed variant keeps its legacy config and gains the template inventory."""
        from src.core.database.repositories.uow import ProductUoW
        from src.core.signals_agent_registry import SignalsAgentRegistry
        from src.services.dynamic_products import generate_variant_id
        from tests.factories import (
            InventoryProfileFactory,
            PricingOptionFactory,
            ProductFactory,
            SignalsAgentFactory,
            TenantFactory,
        )

        tenant_id = "dyn-2993-profile-inventory-repair"
        tenant = TenantFactory(tenant_id=tenant_id, subdomain="dyn-2993-profile-inventory-repair")
        selector = [{"publisher_domain": "publisher.psatest.com", "selection_type": "all"}]
        profile = InventoryProfileFactory(
            tenant=tenant,
            publisher_properties=selector,
            inventory_config={
                "ad_units": ["111", "222"],
                "placements": ["333"],
                "include_descendants": False,
            },
        )
        template = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2993_profile_inventory_repair",
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=5,
            inventory_profile_id=profile.id,
            implementation_config={"priority": 8},
            properties=selector,
        )
        PricingOptionFactory(product=template)
        signal = _make_signal(
            segment_id="seg_2993_profile_inventory_repair",
            name="Profile Inventory Repair",
            value="inv_2993_repair",
            agent_url=tenant.agent_url,
        )
        activation_key = signal["deployments"][0]["activation_key"]
        variant_id = generate_variant_id(template.product_id, activation_key)
        ProductFactory(
            tenant=tenant,
            product_id=variant_id,
            is_dynamic=False,
            is_dynamic_variant=True,
            parent_product_id=template.product_id,
            activation_key=activation_key,
            implementation_config={"priority": 8},
            allowed_principal_ids=None,
        )
        SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
        real_registry = SignalsAgentRegistry()
        with (
            patch.object(SignalsAgentRegistry, "_fetch_signals_operator", AsyncMock(return_value=[signal])),
            patch("src.services.dynamic_products.get_signals_agent_registry", return_value=real_registry),
        ):
            result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

        assert result == [variant_id]
        with ProductUoW(tenant_id) as uow:
            variant = uow.products.get_by_id_with_pricing(variant_id)
            assert variant is not None
            assert variant.inventory_profile_id is None
            assert variant.implementation_config["priority"] == 8
            assert variant.implementation_config["targeted_ad_unit_ids"] == ["111", "222"]
            assert variant.implementation_config["targeted_placement_ids"] == ["333"]
            assert variant.implementation_config["include_descendants"] is False
            criteria = variant.implementation_config["custom_targeting_keys"]["groups"][0]["criteria"]
            assert criteria == [{"keyId": "11001", "values": [{"name": "inv_2993_repair"}], "exclude": False}]
            assert variant.effective_implementation_config == variant.implementation_config

    def test_concurrent_pricing_backfill_creates_one_option_per_template_option(self, factory_session):
        """Two app instances repairing the same legacy variant must not both insert pricing rows."""
        import threading

        from src.core.database.repositories.uow import ProductUoW
        from src.services.dynamic_products import repair_variant_from_template
        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory

        tenant_id = "dyn-2291-concurrent"
        template_id = "tmpl_2291_concurrent"
        variant_id = "tmpl_2291_concurrent__variant_legacy"
        tenant = TenantFactory(tenant_id=tenant_id)
        template = ProductFactory(
            tenant=tenant,
            product_id=template_id,
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=5,
        )
        PricingOptionFactory(product=template)
        ProductFactory(
            tenant=tenant,
            product_id=variant_id,
            is_dynamic=False,
            is_dynamic_variant=True,
            parent_product_id=template_id,
            allowed_principal_ids=None,
        )
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def repair() -> None:
            try:
                with ProductUoW(tenant_id) as uow:
                    variant = uow.products.get_by_id_with_pricing(variant_id)
                    tmpl = uow.products.get_by_id_with_pricing(template_id)
                    assert variant is not None and tmpl is not None
                    barrier.wait(timeout=30)
                    repair_variant_from_template(variant, tmpl, uow.products)
            except BaseException as exc:  # noqa: BLE001 - the thread assertion reports it
                errors.append(exc)

        threads = [threading.Thread(target=repair) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        assert errors == []
        with ProductUoW(tenant_id) as uow:
            repaired = uow.products.get_by_id_with_pricing(variant_id)
            assert repaired is not None
            assert [option.pricing_option_id for option in repaired.pricing_options] == ["cpm_usd_fixed"]

    def test_activation_key_is_merged_into_variant_booking_targeting(self, factory_session):
        """A generated variant targets its own signal, ANDed with the template's targeting (#2291)."""
        from src.core.database.repositories.uow import ProductUoW
        from src.core.signals_agent_registry import SignalsAgentRegistry
        from tests.factories import PricingOptionFactory, ProductFactory, SignalsAgentFactory, TenantFactory

        tenant_id = "dyn-2291-activation-targeting"
        tenant = TenantFactory(tenant_id=tenant_id, subdomain="dyn-2291-activation-targeting")
        template = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2291_activation",
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=5,
            implementation_config={
                "priority": 8,
                "targeted_ad_unit_ids": ["111"],
                "custom_targeting_keys": {
                    "groups": [{"criteria": [{"keyId": "900", "values": [{"name": "existing"}]}]}]
                },
            },
        )
        PricingOptionFactory(product=template)
        SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
        signal = _make_signal(
            segment_id="seg_2291_activation",
            name="Auto Intenders",
            value="auto_2291",
            key="11001",
            agent_url=tenant.agent_url,
        )
        real_registry = SignalsAgentRegistry()
        with (
            patch.object(SignalsAgentRegistry, "_fetch_signals_operator", AsyncMock(return_value=[signal])),
            patch("src.services.dynamic_products.get_signals_agent_registry", return_value=real_registry),
        ):
            result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

        assert len(result) == 1
        with ProductUoW(tenant_id) as uow:
            variant = uow.products.get_by_id_with_pricing(result[0])
            assert variant is not None
            assert variant.implementation_config["targeted_ad_unit_ids"] == ["111"]
            assert variant.implementation_config["custom_targeting_keys"] == {
                "groups": [
                    {
                        "criteria": [
                            {"keyId": "900", "values": [{"name": "existing"}], "exclude": False},
                            {"keyId": "11001", "values": [{"name": "auto_2291"}], "exclude": False},
                        ]
                    }
                ]
            }


class TestSignalActivationTargetingGuards:
    """Review 8208271489: unmappable audiences, legacy repair targeting, destination match."""

    def test_unmapped_named_key_and_missing_axe_include_key_are_omitted(self, factory_session):
        from src.core.database.repositories.uow import ProductUoW
        from src.core.signals_agent_registry import SignalsAgentRegistry
        from tests.factories import (
            AdapterConfigFactory,
            PricingOptionFactory,
            ProductFactory,
            SignalsAgentFactory,
            TenantFactory,
        )

        tenant_id = "dyn-2993-target-guards"
        tenant = TenantFactory(tenant_id=tenant_id, subdomain="dyn-2993-target-guards")
        AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
        template = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2993_guard",
            is_dynamic=True,
            is_dynamic_variant=False,
            signals_agent_ids=["sig_agent_1"],
            max_signals=10,
            implementation_config={"priority": 8, "targeted_ad_unit_ids": ["111"]},
        )
        PricingOptionFactory(product=template)
        SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
        mapped_sports = _make_signal(
            segment_id="seg_sports", name="Sports", key="interest", value="sports", agent_url=tenant.agent_url
        )
        mapped_auto = _make_signal(
            segment_id="seg_auto", name="Auto", key="interest", value="auto", agent_url=tenant.agent_url
        )
        unknown_key = _make_signal(
            segment_id="seg_unknown", name="Unknown", key="unknown_key", value="x", agent_url=tenant.agent_url
        )
        segment_without_axe = _make_signal(
            segment_id="seg_segment", name="Segment", key_type="segment_id", value="seg_42", agent_url=tenant.agent_url
        )
        real_registry = SignalsAgentRegistry()
        with (
            patch.object(
                SignalsAgentRegistry,
                "_fetch_signals_operator",
                AsyncMock(return_value=[mapped_sports, mapped_auto, unknown_key, segment_without_axe]),
            ),
            patch("src.services.dynamic_products.get_signals_agent_registry", return_value=real_registry),
        ):
            result = asyncio.run(generate_variants_for_brief(tenant_id, "targeting brief", tenant.agent_url))

        assert len(result) == 2
        with ProductUoW(tenant_id) as uow:
            for variant_id in result:
                variant = uow.products.get_by_id_with_pricing(variant_id)
                assert variant is not None
                assert variant.implementation_config["targeted_ad_unit_ids"] == ["111"]
                criteria = variant.implementation_config["custom_targeting_keys"]["groups"][0]["criteria"]
                assert [criterion["keyId"] for criterion in criteria] == ["123"]

    @pytest.mark.asyncio
    async def test_legacy_repair_applies_activation_targeting_without_fresh_signals(self, integration_db):
        from src.core.database.repositories.uow import ProductUoW
        from tests.factories import AdapterConfigFactory, PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2993-legacy-target"
        variant_id = "tmpl_2993_legacy__variant_legacy"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2993_legacy",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
                implementation_config={"targeted_ad_unit_ids": ["111"]},
            )
            PricingOptionFactory(product=template)
            ProductFactory(
                tenant=tenant,
                product_id=variant_id,
                is_dynamic=False,
                is_dynamic_variant=True,
                parent_product_id="tmpl_2993_legacy",
                implementation_config={"targeted_ad_unit_ids": ["111"]},
                activation_key={"type": "key_value", "key": "interest", "value": "sports"},
                allowed_principal_ids=None,
            )
            # No fresh signals in this request; the catalogue read must repair targeting first.
            env.mock["dynamic_variants"].return_value = []

            response = await env.call_impl(brief="test brief")

        served = next((product for product in response.products if product.product_id == variant_id), None)
        assert served is not None
        assert served.pricing_options and served.pricing_options[0].pricing_option_id == "cpm_usd_fixed"
        with ProductUoW(tenant_id) as uow:
            repaired = uow.products.get_by_id_with_pricing(variant_id)
            assert repaired is not None
            criteria = repaired.implementation_config["custom_targeting_keys"]["groups"][0]["criteria"]
            assert criteria == [{"keyId": "123", "values": [{"name": "sports"}], "exclude": False}]

    @pytest.mark.asyncio
    async def test_stale_legacy_variant_with_unmapped_key_is_not_offered(self, integration_db):
        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = "dyn-2993-legacy-unmapped"
        variant_id = "tmpl_2993_unmapped__variant_legacy"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id="tmpl_2993_unmapped",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
                implementation_config={"targeted_ad_unit_ids": ["111"]},
            )
            PricingOptionFactory(product=template)
            ProductFactory(
                tenant=tenant,
                product_id=variant_id,
                is_dynamic=False,
                is_dynamic_variant=True,
                parent_product_id="tmpl_2993_unmapped",
                implementation_config={"targeted_ad_unit_ids": ["111"]},
                activation_key={"type": "key_value", "key": "interest", "value": "sports"},
                allowed_principal_ids=None,
            )
            env.mock["dynamic_variants"].return_value = []

            response = await env.call_impl(brief="test brief")

        assert variant_id not in [product.product_id for product in response.products]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("activation_key", "label"), [(None, "none"), ({}, "empty")])
    @pytest.mark.parametrize("reload_variant", [False, True], ids=["initial", "reloaded"])
    async def test_stale_legacy_variant_with_missing_or_empty_key_is_not_offered(
        self, integration_db, activation_key, label, reload_variant
    ):
        from tests.factories import PricingOptionFactory, ProductFactory, TenantFactory
        from tests.harness.product import ProductEnv

        tenant_id = f"dyn-2993-key-{label}"
        variant_id = f"tmpl_2993_key_{label}__variant_legacy"
        static_id = f"prod_2993_static_{label}"
        with ProductEnv(tenant_id=tenant_id, principal_id="principal-1") as env:
            tenant = TenantFactory(tenant_id=tenant_id)
            template = ProductFactory(
                tenant=tenant,
                product_id=f"tmpl_2993_key_{label}",
                is_dynamic=True,
                is_dynamic_variant=False,
                signals_agent_ids=["sig_agent_1"],
                max_signals=5,
                implementation_config={"targeted_ad_unit_ids": ["111"]},
            )
            PricingOptionFactory(product=template)
            ProductFactory(
                tenant=tenant,
                product_id=variant_id,
                is_dynamic=False,
                is_dynamic_variant=True,
                parent_product_id=template.product_id,
                implementation_config={"targeted_ad_unit_ids": ["111"]},
                activation_key=activation_key,
                allowed_principal_ids=None,
            )
            static_product = ProductFactory(tenant=tenant, product_id=static_id)
            PricingOptionFactory(product=static_product)
            # A returned ID can outlive the key between generation and the fresh catalogue read.
            env.mock["dynamic_variants"].return_value = [variant_id] if reload_variant else []

            response = await env.call_impl(brief="test brief")

        ids = [product.product_id for product in response.products]
        assert variant_id not in ids
        assert static_id in ids

    @pytest.mark.parametrize(("activation_key", "label"), [(None, "none"), ({}, "empty")])
    def test_variant_with_missing_or_empty_key_is_refused_at_booking(self, factory_session, activation_key, label):
        from src.core.database.repositories.product import ProductRepository
        from src.core.exceptions import AdCPProductUnavailableError
        from tests.factories import AdapterConfigFactory, ProductFactory, TenantFactory

        tenant = TenantFactory(tenant_id=f"dyn-2993-book-{label}")
        AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
        variant = ProductFactory(
            tenant=tenant,
            product_id=f"tmpl_2993_book_{label}__variant",
            is_dynamic=False,
            is_dynamic_variant=True,
            implementation_config={"targeted_ad_unit_ids": ["111"]},
            activation_key=activation_key,
        )

        with pytest.raises(AdCPProductUnavailableError) as exc_info:
            ProductRepository(factory_session, tenant.tenant_id).line_item_config(variant)

        assert exc_info.value.error_code == "PRODUCT_UNAVAILABLE"

    def test_variant_books_its_activation_key_criterion(self, factory_session):
        from src.core.database.repositories.product import ProductRepository
        from tests.factories import AdapterConfigFactory, ProductFactory, TenantFactory

        tenant = TenantFactory(tenant_id="dyn-2993-book-mapped")
        AdapterConfigFactory(tenant=tenant, custom_targeting_keys={"interest": "123"})
        variant = ProductFactory(
            tenant=tenant,
            product_id="tmpl_2993_book_mapped__variant",
            is_dynamic=False,
            is_dynamic_variant=True,
            implementation_config={"targeted_ad_unit_ids": ["111"]},
            activation_key={"type": "key_value", "key": "interest", "value": "sports"},
        )

        config = ProductRepository(factory_session, tenant.tenant_id).line_item_config(variant)

        assert config["targeted_ad_unit_ids"] == ["111"]
        assert config["custom_targeting_keys"] == {
            "groups": [{"criteria": [{"keyId": "123", "values": [{"name": "sports"}], "exclude": False}]}]
        }
