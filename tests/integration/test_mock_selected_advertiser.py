"""Typed Mock operations honor the selected binding before effects.

This is the internal adapter contract, which has no wire caller yet. Existing
Mapping construction remains a compatibility lane; no production method is patched.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from src.adapters.base import LegacyCreativePlan, LegacyPlan, LegacyUpdatePlan
from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.core.adapter_delivery import MediaBuyDeliveryInputs
from src.core.adapter_types import AssignmentToTraffic, Budget
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas import ReportingPeriod
from tests.factories import PrincipalFactory, TenantFactory
from tests.factories.account import AccountFactory, AgentAccountAccessFactory
from tests.factories.adapter import BuyToPlaceFactory, CreativeToTrafficFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def mock_scope(factory_session):
    tenant = TenantFactory()
    row = PrincipalFactory(tenant=tenant, platform_mappings={"mock": {"advertiser_id": "legacy-advertiser"}})
    selected = AccountFactory(tenant=tenant, sandbox=True)
    other = AccountFactory(tenant=tenant, sandbox=True)
    for account in (selected, other):
        AgentAccountAccessFactory(tenant=tenant, principal=row, account=account)
    identity = PrincipalFactory.make_identity(
        tenant_id=tenant.tenant_id, principal_id=row.principal_id, platform_mappings=row.platform_mappings
    )
    buy = BuyToPlaceFactory.build(advertiser_id=selected.account_id, po_number=tenant.tenant_id)
    other_id = other.account_id
    legacy = MockAdServer(
        config={},
        principal=identity.principal,
        tenant_id=identity.tenant_id,
        order_name_template=None,
        tenant_ai_config=None,
    )
    before_ids = set(legacy._media_buys)
    try:
        plan = legacy.plan(buy)
        assert isinstance(plan, LegacyPlan)
        placed = legacy.execute(plan)
        yield identity, buy, placed, other_id, legacy
    finally:
        for order_id in set(legacy._media_buys) - before_ids:
            legacy._media_buys.pop(order_id)


def _operate(adapter, operation, buy, placed):
    if operation == "create":
        new_buy = buy.model_copy(
            update={"media_buy_id": buy.media_buy_id + "-next", "po_number": buy.po_number + "-next"}
        )
        plan = adapter.plan(new_buy)
        assert isinstance(plan, LegacyPlan)
        return adapter.execute(plan)
    if operation == "update":
        plan = adapter.plan_update(
            placed, [Budget(package_id=buy.packages[0].package_id, budget=Decimal("65"), volume=20000)]
        )
        assert isinstance(plan, LegacyUpdatePlan)
        return adapter.execute_update(plan)
    if operation == "creatives":
        creative = CreativeToTrafficFactory.build()
        plan = adapter.plan_creatives(
            placed, [AssignmentToTraffic(package_id=buy.packages[0].package_id, creative=creative)]
        )
        assert isinstance(plan, LegacyCreativePlan)
        return adapter.execute_creatives(plan)
    package_line_item_ids = tuple(
        (package_id, line_item_id)
        for package_id, line_item_ids in placed.line_items.items()
        for line_item_id in line_item_ids
    )
    if operation == "report":
        end = datetime.now(UTC)
        return adapter.report(
            placed,
            ReportingPeriod(start=end - timedelta(days=1), end=end),
            delivery_inputs=MediaBuyDeliveryInputs(
                currency=buy.currency,
                package_line_item_ids=package_line_item_ids,
                # This fixture's default Mock config disables delivery simulation.
                simulated_response=None,
            ),
        )
    assert operation == "snapshot"
    with MediaBuyUoW(adapter.tenant_id) as uow:
        assert uow.media_buys is not None
        # Query only the placement's actual IDs; Mock may book no vendor line IDs.
        cached_stats = uow.media_buys.snapshot_stats([line_item_id for _, line_item_id in package_line_item_ids])
    return adapter.snapshot([placed], cached_stats=cached_stats)


@pytest.mark.parametrize("operation", ("create", "update", "creatives", "report", "snapshot"))
@pytest.mark.parametrize("selection", ("unbound", "different"))
def test_typed_mock_refuses_unbound_or_mismatched_selection_before_effects(mock_scope, operation, selection):
    identity, buy, placed, other_id, _ = mock_scope
    selected = {} if selection == "unbound" else {"advertiser_id": other_id}
    # Unbound identity deliberately has no Mock mapping: it isolates the
    # existing guard bypass from the independently tested constructor fallback.
    if selection == "unbound":
        identity = PrincipalFactory.make_identity(tenant_id=identity.tenant_id, platform_mappings={})
    adapter = MockAdServer.from_connection_config(MockConnectionConfig(), identity=identity, **selected)
    before = deepcopy(adapter._media_buys)

    with pytest.raises(AdCPConfigurationError) as fault:
        _operate(adapter, operation, buy, placed)

    assert fault.value.field == "advertiser_id"
    assert adapter._media_buys == before


@pytest.mark.parametrize("operation", ("create", "update", "creatives", "report", "snapshot"))
def test_typed_mock_accepts_matching_selected_account(mock_scope, operation):
    identity, buy, placed, _, _ = mock_scope
    adapter = MockAdServer.from_connection_config(
        MockConnectionConfig(), identity=identity, advertiser_id=buy.advertiser_id
    )
    assert adapter.adapter_principal_id != identity.principal.get_adapter_id("mock")

    result = _operate(adapter, operation, buy, placed)

    if operation == "create":
        assert result.advertiser_id == buy.advertiser_id
        assert result.order_id in adapter._media_buys
    elif operation == "update":
        assert result == placed
    elif operation == "creatives":
        assert len(result) == 1
        assert result[0].outcome.kind == "success"
        assert adapter._media_buys[placed.order_id]["creatives"]
    elif operation == "report":
        assert result.media_buy_id == placed.order_id
    else:
        assert placed.order_id in result
        assert buy.packages[0].package_id in result[placed.order_id]


def test_typed_mock_requires_caller_facts_for_reporting(mock_scope):
    identity, buy, placed, _, _ = mock_scope
    adapter = MockAdServer.from_connection_config(
        MockConnectionConfig(), identity=identity, advertiser_id=buy.advertiser_id
    )
    end = datetime.now(UTC)
    with pytest.raises(AdCPConfigurationError) as report_error:
        adapter.report(placed, ReportingPeriod(start=end - timedelta(days=1), end=end))
    assert report_error.value.field == "delivery_inputs"

    with pytest.raises(AdCPConfigurationError) as snapshot_error:
        adapter.snapshot([placed])
    assert snapshot_error.value.field == "cached_stats"


def test_mapping_mock_keeps_its_existing_unbound_execution_compatibility(mock_scope):
    _, buy, placed, _, legacy = mock_scope

    assert legacy.connection_config is None
    assert legacy.adapter_principal_id != buy.advertiser_id
    result = _operate(legacy, "create", buy, placed)

    assert result.advertiser_id == buy.advertiser_id
    assert result.order_id in legacy._media_buys
