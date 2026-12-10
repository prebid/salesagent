"""Internal runtime declarations before their buyer-facing consumer is activated.

These declarations have no standalone wire operation. Normal adapter construction
and an accepted real plan use the PostgreSQL harness without owned-code patches.
"""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from freezegun import freeze_time

from src.adapters import get_adapter_schemas
from src.adapters.base import AdServerAdapter, LegacyAdServerAdapter, LegacyPlan
from src.adapters.connection_config import decode_connection_config
from src.adapters.mock_ad_server import MockAdServer, MockProductConfig
from src.core.adapter_types import NoProductConfig, ProductConfig
from tests.factories import AdapterConfigFactory, PrincipalFactory, TenantFactory
from tests.factories.adapter import BuyToPlaceFactory
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def metadata_adapter(integration_db) -> Iterator[MockAdServer]:
    with BareIntegrationEnv():
        tenant = TenantFactory(ad_server="mock")
        principal = PrincipalFactory(tenant=tenant)
        identity = PrincipalFactory.make_identity(
            tenant_id=tenant.tenant_id,
            principal_id=principal.principal_id,
            platform_mappings=principal.platform_mappings,
        )
        row = AdapterConfigFactory(tenant=tenant, adapter_type="mock", config_json={})
        _, config = decode_connection_config(row.adapter_type, row.config_json, {})
        yield MockAdServer.from_connection_config(config, identity=identity)


@pytest.mark.parametrize(
    ("adapter_class", "runtime_config_class"),
    (
        (AdServerAdapter, ProductConfig),
        (LegacyAdServerAdapter, NoProductConfig),
        (MockAdServer, NoProductConfig),
    ),
)
def test_runtime_product_config_defaults_are_separate_from_ui_metadata(
    metadata_adapter, adapter_class, runtime_config_class
):
    assert isinstance(metadata_adapter, LegacyAdServerAdapter)
    assert adapter_class.runtime_product_config_class is runtime_config_class


def test_mock_ui_product_metadata_remains_the_registered_ui_schema(metadata_adapter):
    schemas = get_adapter_schemas("mock")

    assert type(metadata_adapter).product_config_class is MockProductConfig
    assert schemas is not None
    assert schemas.product_config is MockProductConfig
    assert schemas.product_config.model_fields["daily_impressions"].default == 10000


@freeze_time("2030-01-01")
def test_accepted_legacy_plan_has_unknown_planned_line_sizes_by_default(metadata_adapter):
    # This keeps the current clock-reading Mock preflight inputs valid. It is
    # determinism for this metadata contract, not evidence of planner purity.
    buy = BuyToPlaceFactory.build(
        start_time=datetime(2030, 1, 2, tzinfo=UTC),
        end_time=datetime(2030, 2, 1, tzinfo=UTC),
    )
    plan = metadata_adapter.plan(buy)

    assert isinstance(plan, LegacyPlan)
    assert plan.buy.media_buy_id == buy.media_buy_id
    assert plan.buy.packages == buy.packages
    assert metadata_adapter.planned_line_item_creative_sizes(plan) is None
