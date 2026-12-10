"""Native naming uses the tenant's actual resolved AI configuration.

This private vendor naming behavior has no protocol writer. The actual factory,
models, planner, executor and database run; only Google's SOAP SDK and the external
pydantic-ai Agent.run boundary are replaced. Planning must not ask the model, and
replay must reuse the vendor-held name without asking again.
Seller manual-approval workflow metadata is owned and graded by the seller layer.
"""

from types import SimpleNamespace

import pytest
from pydantic_ai.exceptions import ModelHTTPError

from src.adapters import get_adapter
from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.mock_ad_server import MockConnectionConfig
from src.adapters.mock_operations import _bookings
from src.core.adapter_types import AdServerConnection, PlanRefusal
from src.core.schemas.account import Account
from src.core.tenant_context import TenantContext
from src.core.utils.encryption import encrypt_api_key
from src.services.ai.agents.naming_agent import OrderName
from tests.factories import PrincipalFactory, ProductFactory, TenantFactory
from tests.harness.gam_native import NativeGamEnv
from tests.helpers.settings_injection import PlatformAICredential

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_AI_NAME = "Seller AI Order Name"
_SELLER_AI = pytest.mark.parametrize(
    "ai_config,legacy_key",
    [
        ({"provider": "anthropic", "model": "claude-x", "api_key": "tenant-owned-naming-key"}, None),
        (None, "tenant-owned-legacy-key"),
    ],
    ids=["ai_config", "legacy_gemini_api_key"],
)


class NamingEnv(NativeGamEnv):
    EXTERNAL_PATCHES = {**NativeGamEnv.EXTERNAL_PATCHES, "model_run": "pydantic_ai.Agent.run"}
    ASYNC_PATCHES = {"model_run"}

    def prepare(self, adapter_key, *, ai_config, legacy_key=None, template="{auto_name}", sandbox=False):
        self.arrange()
        self.mock["model_run"].return_value = SimpleNamespace(output=OrderName(name=_AI_NAME))
        tenant = TenantFactory(ai_config=ai_config, gemini_api_key=legacy_key, order_name_template=template)
        principal = PrincipalFactory(
            tenant=tenant,
            platform_mappings={"google_ad_manager": {"advertiser_id": "123"}, "mock": {"advertiser_id": "123"}},
        )
        identity = PrincipalFactory.make_identity(
            tenant=TenantContext.from_orm_model(tenant),
            principal_id=principal.principal_id,
            platform_mappings=principal.platform_mappings,
        )
        if sandbox:
            identity = PrincipalFactory.make_account_identity(
                identity, Account(account_id="acc_sandbox_naming", name="Sandbox", status="active", sandbox=True)
            )
        config = (
            MockConnectionConfig()
            if adapter_key == "mock"
            else GAMConnectionConfig(
                network_code="123456",
                trafficker_id="2000001",
                network_time_zone="UTC",
                network_currency_code="USD",
                encrypted_refresh_token=encrypt_api_key("test-refresh-token"),
                order_name_template=template,
            )
        )
        connection = AdServerConnection(
            connection_id="name-conn", tenant_id=tenant.tenant_id, adapter_key=adapter_key, config=config
        )
        self._identity, self.connection = identity, connection
        self.adapter = get_adapter(identity, connection, simulation_source=None)
        product = ProductFactory(
            tenant=tenant,
            delivery_type="non_guaranteed",
            implementation_config={}
            if adapter_key == "mock"
            else {"targeted_ad_unit_ids": ["4000001"], "creative_placeholders": [{"width": 300, "height": 250}]},
        )
        schema = self.adapter.product_config_class
        self.buy = self.buy_for_product(product, config_class=schema)
        self.buy = self.buy.model_copy(
            update={
                "connection_id": connection.connection_id,
                "media_buy_id": product.product_id,
                "advertiser_id": self.adapter.advertiser_id,
                "brand": {"domain": "naming.example.com"},
            }
        )
        self.simulated = adapter_key == "mock" or sandbox

    def held_name(self, placed):
        if self.simulated:
            return _bookings[(placed.connection_id, placed.media_buy_id)].get("name")
        [order] = self.client.created_objects[("OrderService", "createOrders")]
        return order["name"]

    def book(self):
        plan = self.adapter.plan(self.buy)
        assert not isinstance(plan, PlanRefusal), plan
        assert self.mock["model_run"].await_count == 0, "pure planning asked an external model"
        return plan, self.adapter.execute(plan)


@pytest.mark.parametrize("adapter_key,sandbox", [("mock", False), ("google_ad_manager", False), ("mock", True)])
@_SELLER_AI
def test_native_name_uses_seller_ai_once_and_replay_reuses_held_order(
    integration_db, adapter_key, sandbox, ai_config, legacy_key
):
    with PlatformAICredential(), NamingEnv() as env:
        env.prepare(adapter_key, ai_config=ai_config, legacy_key=legacy_key, sandbox=sandbox)
        plan, placed = env.book()
        assert env.mock["model_run"].await_count == 1
        name = env.held_name(placed)
        assert name == _AI_NAME if env.simulated else name.startswith(_AI_NAME + " [adcp:")
        assert env.adapter.execute(plan) == placed
        assert env.held_name(placed) == name
        assert env.mock["model_run"].await_count == 1


@_SELLER_AI
def test_default_template_does_not_ask_for_unused_ai_name(integration_db, ai_config, legacy_key):
    with PlatformAICredential(), NamingEnv() as env:
        env.prepare(
            "mock",
            ai_config=ai_config,
            legacy_key=legacy_key,
            template="{campaign_name|brand_name} - {media_buy_id} - {date_range}",
        )
        _, placed = env.book()
        assert env.mock["model_run"].await_count == 0
        assert env.held_name(placed).startswith("naming.example.com - ")


@pytest.mark.parametrize("sandbox", [False, True])
def test_seller_template_is_kept_for_native_mock(integration_db, sandbox):
    with PlatformAICredential(), NamingEnv() as env:
        env.prepare("mock", ai_config=None, template="Sandbox {brand_name}", sandbox=sandbox)
        _, placed = env.book()
        assert env.held_name(placed) == "Sandbox naming.example.com"
        assert env.mock["model_run"].await_count == 0


def test_provider_failure_falls_back_to_brand_name(integration_db):
    with PlatformAICredential(), NamingEnv() as env:
        env.prepare("mock", ai_config={"provider": "gemini", "api_key": "seller-key"})
        env.mock["model_run"].side_effect = ModelHTTPError(status_code=503, model_name="test-model")
        _, placed = env.book()
        assert env.mock["model_run"].await_count == 1
        assert env.held_name(placed) == "naming.example.com"


def test_naming_defect_propagates_without_accepting_a_mock_order(integration_db):
    with PlatformAICredential(), NamingEnv() as env:
        env.prepare("mock", ai_config={"provider": "gemini", "api_key": "seller-key"})
        env.mock["model_run"].side_effect = ValueError("naming defect")
        with pytest.raises(ValueError, match="naming defect"):
            env.book()
        assert (env.buy.connection_id, env.buy.media_buy_id) not in _bookings


def test_unusable_seller_ai_does_not_take_platform_credential(integration_db):
    with PlatformAICredential("platform-gemini-key"), NamingEnv() as env:
        env.prepare("mock", ai_config={"provider": "anthropic", "model": "claude-x"}, sandbox=True)
        _, placed = env.book()
        assert env.mock["model_run"].await_count == 0
        assert env.held_name(placed) == "naming.example.com"


@pytest.mark.parametrize("missing", ["trafficker_id", "network_time_zone", "network_currency_code"])
def test_native_factory_does_not_fill_missing_onboarding_facts_by_contacting_gam(integration_db, missing):
    from tests.helpers.gam_client import SoapObject

    with PlatformAICredential(), NamingEnv() as env:
        env.prepare("google_ad_manager", ai_config=None, template="{brand_name}")
        network = env.client.GetService("NetworkService")
        network.getCurrentNetwork.return_value = SoapObject(
            timeZone="UTC", currencyCode="USD", secondaryCurrencyCodes=[]
        )
        config = env.connection.config.model_copy(update={missing: None})
        connection = env.connection.model_copy(update={"config": config})
        adapter = get_adapter(env.identity, connection, simulation_source=None)
        plan = adapter.plan(env.buy)
        assert isinstance(plan, PlanRefusal), plan
        assert [(problem.code, problem.field) for problem in plan.problems] == [("CONFIGURATION_ERROR", missing)]
        assert network.getCurrentNetwork.call_count == 0
        assert env.client.GetService("UserService").getCurrentUser.call_count == 0
