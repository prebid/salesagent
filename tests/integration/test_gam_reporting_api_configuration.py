"""The GAM reporting routes read a tenant's ad server and a principal's advertiser id from the model.

A tenant is on Google Ad Manager when either its legacy ``ad_server`` column or its adapter
config says so (``Tenant.is_gam_tenant``), and the admin UI stores a principal's advertiser
as ``platform_mappings["google_ad_manager"]["advertiser_id"]`` (``Principal.get_adapter_id``
reads that and the legacy root key). Each case here is a configuration the admin UI writes,
answered with the report rather than a 400.
"""

from unittest.mock import patch

import pytest

from src.core.operator_errors import GAMNotConnected
from tests.factories import AdapterConfigFactory, PrincipalFactory, TenantFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_MODULE = "src.admin.blueprints.gam_reporting_api"


@pytest.fixture
def reporting_service():
    """Stand-in for GAM: the client and the reporting service the routes build from it."""
    with (
        patch(f"{_MODULE}.get_ad_manager_client_for_tenant"),
        patch("scripts.ops.gam_helper.ensure_network_timezone", return_value="America/New_York"),
        patch(f"{_MODULE}.GAMReportingService") as service_class,
    ):
        service = service_class.return_value
        service.get_advertiser_summary.return_value = {"impressions": 7}
        yield service


def test_a_tenant_on_gam_through_its_adapter_config_gets_reporting(
    authenticated_admin_session, bound_factory_session, reporting_service
):
    tenant = TenantFactory(ad_server="mock")
    AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager")

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/gam/reporting/advertiser/123/summary?date_range=today"
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"success": True, "data": {"impressions": 7}}
    reporting_service.get_advertiser_summary.assert_called_once_with(
        advertiser_id="123", date_range="today", requested_timezone="America/New_York"
    )


def test_a_principal_mapped_in_the_admin_ui_gets_its_reporting(
    authenticated_admin_session, bound_factory_session, reporting_service
):
    tenant = TenantFactory(ad_server="google_ad_manager")
    principal = PrincipalFactory(tenant=tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "4242"}})

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/principals/{principal.principal_id}/gam/reporting/summary?date_range=today"
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "success": True,
        "data": {"impressions": 7, "principal_id": principal.principal_id},
    }
    reporting_service.get_advertiser_summary.assert_called_once_with(
        advertiser_id="4242", date_range="today", requested_timezone="America/New_York"
    )


_SERVICE_ACCOUNT_WITHOUT_KEY = {"gam_auth_method": "service_account", "gam_network_code": "12345678"}


@pytest.mark.parametrize(
    ("ad_server", "adapter_config"),
    [
        pytest.param("google_ad_manager", None, id="no-adapter-config"),
        pytest.param("google_ad_manager", {"gam_auth_method": "oauth"}, id="no-network-code"),
        pytest.param("google_ad_manager", _SERVICE_ACCOUNT_WITHOUT_KEY, id="service-account-without-key"),
        # On GAM through its adapter config alone, as the route's own check reads it.
        pytest.param("mock", _SERVICE_ACCOUNT_WITHOUT_KEY, id="gam-through-adapter-config-without-key"),
    ],
)
def test_a_gam_tenant_not_set_up_for_reporting_is_refused(
    authenticated_admin_session, bound_factory_session, ad_server, adapter_config
):
    """Each is a configuration the admin UI writes, so the operator is told what to fix, not a 500."""
    tenant = TenantFactory(ad_server=ad_server)
    if adapter_config is not None:
        AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager", **adapter_config)

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/gam/reporting/advertiser/123/summary?date_range=today"
    )

    assert response.status_code == 409, response.get_json()
    assert response.get_json() == {"success": False, "error": GAMNotConnected.MESSAGE}


@pytest.mark.parametrize(
    ("legacy_key", "selected_key", "error"),
    [
        ("google_ad_manager", "mock", "GAM reporting is only available for tenants using Google Ad Manager"),
        ("mock", "gam", "Invalid advertiser_id format"),
        ("mock", "google_ad_manager", "Invalid advertiser_id format"),
        ("mock", "mock", "GAM reporting is only available for tenants using Google Ad Manager"),
    ],
)
def test_reporting_uses_the_selected_connection(
    authenticated_admin_session, bound_factory_session, legacy_key, selected_key, error
):
    tenant = TenantFactory(ad_server=legacy_key)
    AdapterConfigFactory(tenant=tenant, adapter_type=selected_key)

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/gam/reporting?date_range=today&advertiser_id=invalid"
    )

    assert response.status_code == 400
    assert response.get_json() == {"error": error}


@pytest.mark.parametrize(
    ("legacy", "selected", "supports_gam"),
    [("google_ad_manager", "mock", False), ("mock", "gam", True), ("mock", "google_ad_manager", True)],
)
def test_selected_connection_controls_operator_pages(
    authenticated_admin_session, bound_factory_session, legacy, selected, supports_gam
):
    tenant = TenantFactory(ad_server=legacy)
    AdapterConfigFactory(tenant=tenant, adapter_type=selected)
    principal = PrincipalFactory(tenant=tenant)
    base = f"/tenant/{tenant.tenant_id}"

    dashboard = authenticated_admin_session.get(f"{base}/reporting")
    assert dashboard.status_code == (200 if supports_gam else 400)
    assert (b'id="date-range"' in dashboard.data) is supports_gam
    for path in ("principals/create", f"principals/{principal.principal_id}/edit"):
        form = authenticated_admin_session.get(f"{base}/{path}")
        assert form.status_code == 200
        assert (b'id="gam_advertiser_id"' in form.data) is supports_gam


@pytest.mark.parametrize(
    ("legacy", "selected", "status"),
    [("google_ad_manager", "mock", 400), ("mock", "gam", 409), ("mock", "google_ad_manager", 409)],
)
def test_inventory_sync_checks_the_selected_connection_before_starting_a_job(
    authenticated_admin_session, bound_factory_session, legacy, selected, status
):
    tenant = TenantFactory(ad_server=legacy)
    AdapterConfigFactory(tenant=tenant, adapter_type=selected, gam_network_code=None)
    response = authenticated_admin_session.post(f"/api/tenant/{tenant.tenant_id}/inventory/sync", json={})
    assert response.status_code == status, response.get_json()
    if status == 409:
        assert response.get_json()["error"] == GAMNotConnected.MESSAGE
    else:
        assert "does not require inventory sync" in response.get_json()["error"]
