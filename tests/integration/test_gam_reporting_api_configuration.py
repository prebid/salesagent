"""The GAM reporting routes read a tenant's connection and a principal's advertiser id from the model.

A tenant is on Google Ad Manager when its connection's ``adapter_type`` says so, and the
admin UI stores a principal's advertiser as ``platform_mappings["google_ad_manager"]["advertiser_id"]``
(``Principal.get_adapter_id`` reads that and the legacy root key). Each case here is a
configuration the admin UI writes, answered with the report rather than a 400. Every route
names the connection it reports on.
"""

from unittest.mock import patch

import pytest

from src.core.operator_errors import ConnectionNotFound, GAMNotConnected
from tests.factories import PrincipalFactory, TenantFactory
from tests.factories.core import tenant_connection

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_MODULE = "src.admin.blueprints.gam_reporting_api"


@pytest.fixture
def reporting_service():
    """Stand-in for GAM: the client and the reporting service the routes build from it."""
    with (
        patch(f"{_MODULE}.get_ad_manager_client_for_connection"),
        patch("scripts.ops.gam_helper.ensure_network_timezone", return_value="America/New_York"),
        patch(f"{_MODULE}.GAMReportingService") as service_class,
    ):
        service = service_class.return_value
        service.get_advertiser_summary.return_value = {"impressions": 7}
        yield service


def test_a_tenant_on_gam_through_its_connection_gets_reporting(
    authenticated_admin_session, bound_factory_session, reporting_service
):
    tenant = TenantFactory(connection__adapter_type="google_ad_manager")
    connection_id = tenant_connection(tenant.tenant_id).connection_id

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/connections/{connection_id}/gam/reporting/advertiser/123/summary"
        "?date_range=today"
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"success": True, "data": {"impressions": 7}}
    reporting_service.get_advertiser_summary.assert_called_once_with(
        advertiser_id="123", date_range="today", requested_timezone="America/New_York"
    )


def test_a_principal_mapped_in_the_admin_ui_gets_its_reporting(
    authenticated_admin_session, bound_factory_session, reporting_service
):
    tenant = TenantFactory(connection__adapter_type="google_ad_manager")
    principal = PrincipalFactory(tenant=tenant, platform_mappings={"google_ad_manager": {"advertiser_id": "4242"}})
    connection_id = tenant_connection(tenant.tenant_id).connection_id

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/connections/{connection_id}/principals/{principal.principal_id}"
        "/gam/reporting/summary?date_range=today"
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

#: A connection id no tenant has.
_UNKNOWN_CONNECTION = "no_such_connection"


@pytest.mark.parametrize(
    ("connection", "names_its_connection", "status", "refusal"),
    [
        pytest.param({}, True, 409, GAMNotConnected, id="gam-selected-and-nothing-else"),
        pytest.param({"gam_auth_method": "oauth"}, True, 409, GAMNotConnected, id="no-network-code"),
        pytest.param(_SERVICE_ACCOUNT_WITHOUT_KEY, True, 409, GAMNotConnected, id="service-account-without-key"),
        # The route names a connection the tenant lacks: a tenant that has chosen no ad server,
        # and a GAM tenant whose one connection is another.
        pytest.param(None, False, 404, ConnectionNotFound, id="no-connection"),
        pytest.param(_SERVICE_ACCOUNT_WITHOUT_KEY, False, 404, ConnectionNotFound, id="a-connection-the-tenant-lacks"),
    ],
)
def test_a_gam_tenant_not_set_up_for_reporting_is_refused(
    authenticated_admin_session, bound_factory_session, connection, names_its_connection, status, refusal
):
    """Each is a configuration the admin UI writes, so the operator is told what to fix, not a 500."""
    if connection is None:
        tenant = TenantFactory(connection=None)
    else:
        tenant = TenantFactory(
            connection__adapter_type="google_ad_manager",
            **{f"connection__{column}": value for column, value in connection.items()},
        )
    connection_id = tenant_connection(tenant.tenant_id).connection_id if names_its_connection else _UNKNOWN_CONNECTION

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/connections/{connection_id}/gam/reporting/advertiser/123/summary"
        "?date_range=today"
    )

    assert response.status_code == status, response.get_json()
    assert response.get_json() == {"success": False, "error": refusal.MESSAGE}
