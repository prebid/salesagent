"""A tenant's public landing page answers from its ad server's readiness (``is_configured``).

The landing page is the root route at a host a tenant declares. It shows the pending page until
the tenant's ad server is configured: for Google Ad Manager, a network code AND a credential. A
tenant whose record names an ad server the registry doesn't hold is refused, and the visitor
sees the refusal itself, its code and code-table line, with its status (owner ruling 2026-12-20).

BDD cannot reach this: the landing page is not an AdCP response, so there is no wire, no
transport and no storyboard step to grade it on.
"""

from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from src.adapters import gam
from src.adapters.base import AdapterSettings
from src.core.config import get_settings
from src.core.operator_errors import AdServerNotAvailable
from tests.factories import AdapterConfigFactory, TenantFactory
from tests.factories.core import stand_in_gam_settings
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

HOST = "landing.readiness.example.com"
PENDING = "Pending Configuration"


def _landing_page(settings: AdapterSettings | None, *, unknown_ad_server: str | None = None):
    """The landing page of a tenant on *settings*, or on a record naming *unknown_ad_server*."""
    from src.app import app

    with BareIntegrationEnv() as env:
        tenant = TenantFactory(
            tenant_id="landing-ready",
            name="Readiness Publisher",
            virtual_host=HOST,
            ad_server=settings,
        )
        if unknown_ad_server is not None:
            AdapterConfigFactory(tenant=tenant, adapter_type=unknown_ad_server)
        env._commit_factory_data()
        with patch.object(get_settings().runtime, "adcp_multi_tenant", True):
            return TestClient(app).get("/", headers={"Host": HOST}, follow_redirects=False)


@pytest.mark.parametrize(
    ("settings_for", "pending"),
    [
        pytest.param(lambda: gam.Settings(network_code="12345678"), True, id="network-code-without-a-credential"),
        pytest.param(lambda: stand_in_gam_settings(network_code=None), True, id="credential-without-a-network-code"),
        pytest.param(stand_in_gam_settings, False, id="network-code-and-credential"),
    ],
)
def test_the_landing_page_is_pending_until_google_ad_manager_is_configured(integration_db, settings_for, pending):
    page = _landing_page(settings_for())

    assert page.status_code == 200, page.text[:300]
    assert (PENDING in page.text) is pending


def test_a_tenant_whose_ad_server_is_unknown_shows_the_refusal(integration_db):
    page = _landing_page(None, unknown_ad_server="__no_such_ad_server__")

    assert page.status_code == AdServerNotAvailable.STATUS
    assert AdServerNotAvailable.MESSAGE in page.text
    assert "Error generating landing page" not in page.text
