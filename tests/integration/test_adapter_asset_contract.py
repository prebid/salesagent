"""A stored creative reaches the simulator under its real package and creative identifiers."""

import pytest

from src.adapters.mock_ad_server import MockAdServer, MockProductConfig
from src.core.adapter_types import CreativeTrafficSuccess, PlanRefusal
from src.core.database.repositories.product import ProductRepository
from src.core.tools._creative_delivery import booked_assignment
from src.core.tools._creative_trafficking import _read_for_push
from tests.factories import CreativeAssignmentFactory, CreativeFactory, PrincipalFactory, ProductFactory, TenantFactory
from tests.factories.media_buy import bare_package_row
from tests.harness.gam_native import NativeAdapterEnv
from tests.helpers.media_buy_approval import uploadable_creative

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_the_adapter_names_the_creative_the_builder_named(integration_db):
    with NativeAdapterEnv() as env:
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        product = ProductFactory(tenant=tenant, implementation_config={})
        creative = uploadable_creative(CreativeFactory, tenant=tenant, principal=principal, approved=True)
        buy = env.buy_for_product(product, config_class=MockProductConfig).model_copy(
            update={"media_buy_id": product.product_id}
        )
        identity = PrincipalFactory.make_identity(tenant_id=tenant.tenant_id, principal_id=principal.principal_id)
        adapter = MockAdServer(
            {}, identity.principal, tenant_id=tenant.tenant_id, order_name_template=None, tenant_ai_config=None
        )
        adapter.connection_id = buy.connection_id
        plan = adapter.plan(buy)
        assert not isinstance(plan, PlanRefusal), plan
        placed = adapter.execute(plan)

        package = bare_package_row(buy.media_buy_id, buy.packages[0].package_id)
        assignment = CreativeAssignmentFactory.build(
            creative=creative, media_buy_id=buy.media_buy_id, package_id=package.package_id
        )
        carriers = _read_for_push(
            ProductRepository(env.get_session(), tenant.tenant_id), creative, [package], [assignment]
        )
        term = booked_assignment(assignment, carriers[(package.package_id, creative.creative_id)], ())
        plan = adapter.plan_creatives(placed, [term])
        assert not isinstance(plan, PlanRefusal), plan
        [result] = adapter.execute_creatives(plan)
        assert (result.package_id, result.creative_id) == (package.package_id, creative.creative_id)
        assert isinstance(result.outcome, CreativeTrafficSuccess)
        assert result.outcome.platform_creatives
