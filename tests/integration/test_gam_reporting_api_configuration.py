"""The GAM reporting routes read a tenant's ad server and a principal's advertiser id from the model.

A tenant is on Google Ad Manager when its ``adapter_config`` record says so
(``adapter_type == gam.ID``), and the admin UI stores a principal's advertiser
as ``platform_mappings["google_ad_manager"]["advertiser_id"]`` (``Principal.advertiser_id_on``
reads that and the legacy root key). Each case here is a configuration the admin UI writes,
answered with the report rather than a 400.
"""

from unittest.mock import patch

import pytest

from src.adapters import gam
from src.adapters.gam.settings import OAuth
from src.core.operator_errors import AdServerNotConfigured
from tests.factories import AdapterConfigFactory, PrincipalFactory, TenantFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_MODULE = "src.admin.blueprints.gam_reporting_api"


def _configured() -> gam.Settings:
    """A GAM account the reporting routes read: a network code and a credential.

    Built in the test, not at collection, which has no ENCRYPTION_KEY to encrypt with.
    """
    return gam.Settings(network_code="12345678", auth=OAuth.for_token("stand-in"))


@pytest.fixture
def reporting_service():
    """Stand-in for GAM: the signed-in client and the reporting service the routes build from it."""
    with (
        patch("src.adapters.gam.client.GAMClientManager.get_client"),
        patch(f"{_MODULE}.GAMReportingService") as service_class,
    ):
        service = service_class.return_value
        service.get_advertiser_summary.return_value = {"impressions": 7}
        yield service


def test_a_tenant_on_gam_through_its_adapter_config_gets_reporting(
    authenticated_admin_session, bound_factory_session, reporting_service
):
    tenant = TenantFactory(ad_server=_configured())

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
    tenant = TenantFactory(ad_server=_configured())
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


@pytest.mark.parametrize(
    "settings_for",
    [
        pytest.param(gam.Settings, id="no-credentials"),
        # Never decrypted: the refusal comes before any client is built. Built in the test, not at
        # collection, which has no ENCRYPTION_KEY to encrypt with.
        pytest.param(lambda: gam.Settings(auth=OAuth.for_token("stand-in")), id="no-network-code"),
        pytest.param(lambda: gam.Settings(network_code="12345678"), id="network-code-without-a-credential"),
    ],
)
def test_a_gam_tenant_not_set_up_for_reporting_is_refused(
    authenticated_admin_session, bound_factory_session, settings_for
):
    """Each is a configuration the admin UI writes, so the operator is told what to fix, not a 500."""
    tenant = TenantFactory()
    AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager", settings=settings_for())

    response = authenticated_admin_session.get(
        f"/api/tenant/{tenant.tenant_id}/gam/reporting/advertiser/123/summary?date_range=today"
    )

    assert response.status_code == 409, response.get_json()
    assert response.get_json() == {"success": False, "error": AdServerNotConfigured.MESSAGE}
