"""Integration test for custom targeting values endpoint.

This test validates that the /api/tenant/{id}/targeting/values/{key_id} endpoint
correctly queries GAM in real-time to fetch custom targeting values.
"""

from unittest.mock import ANY, call, patch

import pytest

from src.adapters.gam.inventory_discovery import CustomTargetingValue, GAMInventoryDiscovery
from src.core.operator_errors import AdServerOperationUnsupported
from tests.factories import AdapterConfigFactory, GAMInventoryFactory, TenantFactory
from tests.factories.core import stand_in_gam_settings

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def gam_custom_targeting_key(bound_factory_session):
    """A GAM tenant with OAuth credentials and one synced custom targeting key."""
    tenant = TenantFactory()
    AdapterConfigFactory(
        tenant=tenant,
        adapter_type="google_ad_manager",
        settings=stand_in_gam_settings(),
    )
    key = GAMInventoryFactory(
        tenant=tenant,
        inventory_type="custom_targeting_key",
        inventory_id="11001",
        name="sport",
    )
    return tenant, key


@pytest.fixture
def discover_values():
    """Stand-in for the GAM API: the inventory discovery's values lookup, answering no values by default.

    Autospecced, so each call records the discovery it was asked of as its first argument.
    """
    with patch.object(
        GAMInventoryDiscovery, "discover_custom_targeting_values_for_key", autospec=True, return_value=[]
    ) as discover:
        yield discover


def _values_url(tenant_id, key_id):
    return f"/api/tenant/{tenant_id}/targeting/values/{key_id}"


def test_get_targeting_values_endpoint(authenticated_admin_session, gam_custom_targeting_key, discover_values):
    """Test /api/tenant/{id}/targeting/values/{key_id} queries GAM and returns values."""
    tenant, key = gam_custom_targeting_key
    discover_values.return_value = [
        CustomTargetingValue(
            id="val_001",
            custom_targeting_key_id=key.inventory_id,
            name="basketball",
            display_name="Basketball",
            match_type="EXACT",
            status="ACTIVE",
        ),
        CustomTargetingValue(
            id="val_002",
            custom_targeting_key_id=key.inventory_id,
            name="football",
            display_name="Football",
            match_type="EXACT",
            status="ACTIVE",
        ),
        CustomTargetingValue(
            id="val_003",
            custom_targeting_key_id=key.inventory_id,
            name="soccer",
            display_name="Soccer",
            match_type="BROAD",
            status="INACTIVE",
        ),
    ]

    with patch("googleads.ad_manager.AdManagerClient") as mock_ad_manager_client:
        with patch("googleads.oauth2.GoogleRefreshTokenClient") as mock_oauth_client:
            response = authenticated_admin_session.get(_values_url(tenant.tenant_id, key.inventory_id))

    # The client is built from the tenant's stored credentials and network code.
    mock_oauth_client.assert_called_once_with(client_id=ANY, client_secret=ANY, refresh_token="test_refresh_token")
    mock_ad_manager_client.assert_called_once_with(
        mock_oauth_client.return_value, "Prebid Sales Agent", network_code="123456"
    )
    [discover_call] = discover_values.call_args_list
    assert discover_call == call(ANY, key.inventory_id, max_values=1000)
    discovery = discover_call.args[0]
    assert discovery.tenant_id == tenant.tenant_id
    # Discovery holds that client: a call on one of its services reaches the built client's
    # service (GAMClientManager.get_client and the discovery wrap it to retry quota refusals).
    discovery.client.GetService("CustomTargetingService").getCustomTargetingValuesByStatement("query")
    built_service = mock_ad_manager_client.return_value.GetService.return_value
    built_service.getCustomTargetingValuesByStatement.assert_called_once_with("query")

    # Validate response
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.data}"

    data = response.json
    assert "values" in data
    assert "count" in data
    assert data["count"] == 3

    # Validate value structure
    values = data["values"]
    assert len(values) == 3

    # Check first value (basketball)
    basketball = next((v for v in values if v["name"] == "basketball"), None)
    assert basketball is not None
    assert basketball["id"] == "val_001"
    assert basketball["display_name"] == "Basketball"
    assert basketball["match_type"] == "EXACT"
    assert basketball["status"] == "ACTIVE"
    assert basketball["key_id"] == key.inventory_id
    assert basketball["key_name"] == "sport"

    # Check inactive value (soccer)
    soccer = next((v for v in values if v["name"] == "soccer"), None)
    assert soccer is not None
    assert soccer["status"] == "INACTIVE"
    assert soccer["match_type"] == "BROAD"


def test_get_targeting_values_empty_result(authenticated_admin_session, gam_custom_targeting_key, discover_values):
    """Test endpoint returns empty array when GAM returns no values for key."""
    tenant, key = gam_custom_targeting_key

    response = authenticated_admin_session.get(_values_url(tenant.tenant_id, key.inventory_id))

    assert response.status_code == 200
    data = response.json
    assert data["count"] == 0
    assert data["values"] == []


def test_get_targeting_values_is_never_cached(authenticated_admin_session, gam_custom_targeting_key, discover_values):
    """The values come from GAM live, so no cache may serve an earlier answer (#1045)."""
    tenant, key = gam_custom_targeting_key

    response = authenticated_admin_session.get(_values_url(tenant.tenant_id, key.inventory_id))

    assert response.status_code == 200, response.data
    assert response.headers.get("Cache-Control") == "no-store"


def test_get_targeting_values_tenant_isolation(authenticated_admin_session, bound_factory_session):
    """A tenant running another ad server (the mock) is refused, never answered from another tenant's GAM."""
    key = GAMInventoryFactory(inventory_type="custom_targeting_key")

    response = authenticated_admin_session.get(_values_url(key.tenant_id, key.inventory_id))

    assert response.status_code == 409
    assert response.json == {"success": False, "error": AdServerOperationUnsupported.MESSAGE}


def test_get_targeting_values_requires_auth(admin_client, bound_factory_session):
    """An unauthenticated request is turned away even when the tenant and key exist."""
    key = GAMInventoryFactory(inventory_type="custom_targeting_key")

    response = admin_client.get(_values_url(key.tenant_id, key.inventory_id))

    # A caller that sends no Accept reads JSON, so it is refused rather than sent to sign in.
    assert response.status_code == 401
