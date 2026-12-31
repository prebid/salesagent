"""Pricing row ownership and concurrent variant writes on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest

from src.core.database.product_pricing import PRICING_TERM_COLUMNS
from src.core.database.repositories.product import ProductRepository
from src.core.database.repositories.uow import ProductUoW
from src.services.dynamic_products import (
    create_variant_from_template,
    generate_variant_id,
    generate_variants_from_signals,
)
from tests.factories import PricingOptionFactory, ProductFactory, SignalFactory
from tests.harness._base import BareIntegrationEnv

pytestmark = pytest.mark.requires_db


@pytest.mark.parametrize("is_fixed", [True, False])
def test_inherited_pricing_owns_new_rows_and_json(integration_db, is_fixed):
    with BareIntegrationEnv() as env:
        tenant, _ = env.setup_default_data()
        template = ProductFactory(
            tenant=tenant,
            product_id="template",
            dynamic_template=True,
            template_pricing__pricing_option_id="publisher-option",
            template_pricing__currency="EUR",
            template_pricing__is_fixed=is_fixed,
            template_pricing__rate=Decimal("7.25") if is_fixed else None,
            template_pricing__price_guidance={"floor": 2.5},
            template_pricing__parameters={"publisher_data": {"label": "original"}},
            template_pricing__min_spend_per_package=Decimal("250.00"),
        )
        source = template.pricing_options[0]
        session = env.get_session()
        repository = ProductRepository(session, tenant.tenant_id)
        signal = SignalFactory.payload(key="11001")
        variant = create_variant_from_template(
            template, signal, signal["deployments"][0]["activation_key"], "variant", "brief"
        )
        inherited = variant.pricing_options[0]
        assert inherited.id is None
        for field in ("pricing_option_id", *PRICING_TERM_COLUMNS):
            assert getattr(inherited, field) == getattr(source, field)
        assert inherited.product_id == "variant"
        inherited.price_guidance["floor"] = 3.5
        inherited.parameters["publisher_data"]["label"] = "variant-only"
        assert source.price_guidance == {"floor": 2.5}
        assert source.parameters == {"publisher_data": {"label": "original"}}
        repository.create(variant)
        env.get_session().expire_all()
        stored = repository.get_by_id_with_pricing("variant").pricing_options[0]
        assert stored.id != source.id
        assert stored.price_guidance == {"floor": 3.5}
        assert stored.parameters == {"publisher_data": {"label": "variant-only"}}
        assert source.price_guidance == {"floor": 2.5}
        assert source.parameters == {"publisher_data": {"label": "original"}}


@pytest.mark.parametrize("legacy", [False, True], ids=["new", "unpriced-existing"])
def test_concurrent_variant_writes_keep_one_complete_product(integration_db, legacy):
    key = {"type": "key_value", "key": "11001", "value": "premium"}
    signal = SignalFactory.payload(name="Premium", key="11001", value="premium")
    variant_id = generate_variant_id("template", key)
    with BareIntegrationEnv() as env:
        tenant, _ = env.setup_default_data()
        tenant_id = tenant.tenant_id
        template = ProductFactory(
            tenant=tenant,
            product_id="template",
            dynamic_template=True,
            template_pricing__pricing_option_id="publisher-cpm",
            template_pricing__rate=Decimal("7.25"),
        )
        PricingOptionFactory(product=template, pricing_option_id="publisher-cpc", pricing_model="cpc")
        if legacy:
            ProductFactory(
                tenant=tenant,
                product_id=variant_id,
                parent_product_id="template",
                is_dynamic_variant=True,
                activation_key=key,
            )
        env.get_session()
        ready = Barrier(4)

        def discover():
            with ProductUoW(tenant_id) as uow:
                assert uow.products is not None
                templates = uow.products.list_dynamic_templates()
                ready.wait(timeout=20)
                variants = generate_variants_from_signals(uow.products, templates[0], [signal], "premium")
                return [(variant.product_id, len(variant.pricing_options)) for variant in variants]

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: discover(), range(4)))
        assert outcomes == [[(variant_id, 2)]] * 4
        session = env.get_session()
        session.expire_all()
        repository = ProductRepository(session, tenant_id)
        stored = repository.get_by_id_with_pricing(variant_id)
        assert sorted(option.pricing_option_id for option in stored.pricing_options) == [
            "publisher-cpc",
            "publisher-cpm",
        ]
        assert sorted(product.product_id for product in repository.list_all()) == ["template", variant_id]


def test_failed_variant_discards_only_its_queued_effects(integration_db):
    fired = []
    with BareIntegrationEnv() as env:
        tenant, _ = env.setup_default_data()
        template = ProductFactory(tenant=tenant, dynamic_template=True)
        tenant_id, template_id = tenant.tenant_id, template.product_id
        env.get_session()
        with ProductUoW(tenant_id) as uow:
            repository = uow.products
            template = repository.get_by_id_with_pricing(template_id)
            repository.after_commit(lambda: fired.append("unrelated"))

            def failed_build():
                repository.after_commit(lambda: fired.append("failed-variant"))
                raise RuntimeError("variant cannot be built")

            with pytest.raises(RuntimeError, match="variant cannot be built"):
                repository.get_or_create_variant(template, "invalid", failed_build)
            assert repository.get_by_id("invalid") is None
        assert fired == ["unrelated"]


@pytest.mark.asyncio
async def test_template_retired_during_signals_call_cannot_generate(factory_session):
    """A separate transaction retires the template before the live registry gets its answer."""
    import asyncio
    from datetime import UTC, datetime
    from unittest.mock import patch

    from src.core.signals_agent_registry import SignalsAgentRegistry
    from src.services.dynamic_products import generate_variants_for_brief
    from tests.factories import SignalsAgentFactory, TenantFactory

    tenant = TenantFactory()
    tenant_id, url = tenant.tenant_id, tenant.agent_url
    ProductFactory(tenant=tenant, product_id="template", dynamic_template=True)
    SignalsAgentFactory(tenant=tenant, agent_url="https://signals.example.com/mcp", enabled=True)
    signal = SignalFactory.payload(key="11001", agent_url=url)

    def retire():
        with ProductUoW(tenant_id) as uow:
            uow.products.update_fields("template", archived_at=datetime.now(UTC))

    async def reply(*args, **kwargs):
        await asyncio.to_thread(retire)
        return [signal]

    with (
        patch.object(SignalsAgentRegistry, "_fetch_signals_operator", side_effect=reply),
        patch("src.services.dynamic_products.get_signals_agent_registry", return_value=SignalsAgentRegistry()),
    ):
        assert await generate_variants_for_brief(tenant_id, "brief", url) == []
    with ProductUoW(tenant_id) as uow:
        [stored] = uow.products.list_all()
        assert stored.product_id == "template" and stored.archived_at is not None


@pytest.mark.parametrize("adapter", ["mock", "google_ad_manager"])
def test_variant_admin_inherits_read_only_access(authenticated_admin_session, bound_factory_session, adapter):
    from tests.factories import TenantFactory
    from tests.helpers.admin_product_form import minimal_product_edit_form

    tenant = TenantFactory(ad_server=adapter)
    tenant_id = tenant.tenant_id
    ProductFactory(tenant=tenant, product_id="source", dynamic_template=True, allowed_principal_ids=["buyer-b"])
    variant = ProductFactory(
        tenant=tenant,
        product_id="saved",
        is_dynamic_variant=True,
        parent_product_id="source",
        allowed_principal_ids=["old-buyer"],
    )
    PricingOptionFactory(product=variant)
    url = f"/tenant/{tenant_id}/products/saved/edit"
    page = authenticated_admin_session.get(url).get_data(as_text=True)
    assert "Allowed principals: buyer-b" in page
    assert "/products/source/edit" in page
    assert 'name="allowed_principal_ids"' not in page
    form = minimal_product_edit_form(name="New label", allowed_principal_ids=["buyer-c"])
    response = authenticated_admin_session.post(url, data=form)
    assert response.status_code == 302
    with ProductUoW(tenant_id) as uow:
        stored = uow.products.get_by_id("saved")
        assert stored.name == "New label"
        assert stored.allowed_principal_ids == ["old-buyer"]
        assert uow.products.get_by_id("source").allowed_principal_ids == ["buyer-b"]


@pytest.mark.asyncio
async def test_variant_visibility_moves_with_template(integration_db):
    from tests.factories import PrincipalFactory, TenantFactory
    from tests.harness.product import ProductEnv

    tenant_id = "dynamic-access-change"
    with ProductEnv(tenant_id=tenant_id, principal_id="buyer-a") as env:
        tenant = TenantFactory(tenant_id=tenant_id)
        for principal in ("buyer-a", "buyer-b"):
            PrincipalFactory(tenant=tenant, principal_id=principal)
        ProductFactory(tenant=tenant, product_id="source", dynamic_template=True, allowed_principal_ids=["buyer-a"])
        variant = ProductFactory(
            tenant=tenant,
            product_id="saved",
            is_dynamic_variant=True,
            parent_product_id="source",
            activation_key={"type": "key_value", "key": "11001", "value": "readers"},
            allowed_principal_ids=["buyer-a"],
        )
        PricingOptionFactory(product=variant)
        before = await env.call_impl(brief="brief")
        assert {p.product_id for p in before.products} == {"source", "saved"}
        with ProductUoW(tenant_id) as uow:
            uow.products.update_fields("source", allowed_principal_ids=["buyer-b"])
        after = await env.call_impl(brief="brief")
        assert not after.products

    with ProductEnv(tenant_id=tenant_id, principal_id="buyer-b") as env:
        env.setup_party(tenant_id, "buyer-b")
        moved = await env.call_impl(brief="brief")
        assert {p.product_id for p in moved.products} == {"source", "saved"}
