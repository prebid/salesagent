"""The stored GAM refresh token is write-only from the admin UI.

The settings page used to render the token into the page (a hidden input and the
manual-entry field's value), so anyone who could open the page could copy a credential
to the publisher's ad server. Now the page never receives it, and the GAM endpoints use
the stored token when the page sends a blank one. These cases go through the real routes
against a real database. Only Google's client library is patched: it is an external
system a test cannot call.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from src.adapters import gam
from src.adapters.gam.settings import OAuth, ServiceAccount
from src.core.adapter_factory import settings_of
from src.core.config import get_settings
from src.core.database.models import AdapterConfig
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.utils.encryption import Secret
from tests.helpers.gam_credentials import service_account_json

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

TENANT_ID = "gam_write_only"
STORED_TOKEN = "1//stored-refresh-token-must-never-reach-the-page"
PRESENTED_TOKEN = "1//freshly-pasted-refresh-token"
NETWORK = {
    "id": "123456",
    "networkCode": "78901234",
    "displayName": "Write-only Test Network",
    "currencyCode": "USD",
    "timeZone": "America/New_York",
}


@pytest.fixture
def gam_tenant(integration_db):
    """A tenant whose GAM adapter has a stored OAuth refresh token."""
    from tests.factories import AdapterConfigFactory, TenantFactory
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv() as env:
        # The GAM record below selects the settings page's adapter template.
        tenant = TenantFactory(tenant_id=TENANT_ID, name="GAM Write Only", subdomain="gamwriteonly")
        AdapterConfigFactory(
            tenant=tenant,
            adapter_type="google_ad_manager",
            settings=gam.Settings(
                network_code=NETWORK["networkCode"], auth=OAuth(refresh_token=Secret.encrypt(STORED_TOKEN))
            ),
        )
        yield env


@pytest.fixture
def google(gam_tenant, authenticated_admin_client):
    """Google's OAuth and Ad Manager clients, with the seller's OAuth app configured.

    Depends on the admin client so the app exists first: ``create_app()`` calls
    ``load_settings()``, which replaces the settings object, so patching before it would
    patch an object the endpoints never read.
    """
    network_service = MagicMock()
    network_service.getAllNetworks.return_value = [NETWORK]
    network_service.getCurrentNetwork.return_value = NETWORK
    user_service = MagicMock()
    user_service.getCurrentUser.return_value = SimpleNamespace(id=99999, name="Test User")
    ad_manager_client = MagicMock()
    ad_manager_client.GetService.side_effect = lambda name, **kw: (
        network_service if name == "NetworkService" else user_service
    )
    gam_auth = get_settings().auth
    with (
        patch.object(gam_auth, "gam_oauth_client_id", "fake-id.apps.googleusercontent.com"),
        patch.object(gam_auth, "gam_oauth_client_secret", "GOCSPX-fake-secret"),
        patch("googleads.oauth2.GoogleRefreshTokenClient") as oauth_client,
        patch("googleads.ad_manager.AdManagerClient", return_value=ad_manager_client),
    ):
        yield oauth_client


def _token_google_was_given(oauth_client: MagicMock) -> str:
    return oauth_client.call_args.kwargs["refresh_token"]


def test_the_settings_page_never_contains_the_stored_token(gam_tenant, authenticated_admin_client):
    response = authenticated_admin_client.get(f"/tenant/{TENANT_ID}/settings")
    assert response.status_code == 200
    # the GAM template rendered, in the state that used to carry the token in a hidden input
    assert b"OAuth Token: Configured" in response.data
    assert STORED_TOKEN.encode() not in response.data


def test_a_service_account_tenant_never_falls_back_to_a_stored_token(gam_tenant, google, authenticated_admin_client):
    session = gam_tenant.get_session()
    config = session.scalars(select(AdapterConfig).filter_by(tenant_id=TENANT_ID)).one()
    settings = settings_of(gam, config)
    settings.auth = ServiceAccount.for_key(service_account_json())
    AdapterConfigRepository.store_settings(config, settings)
    session.commit()

    response = authenticated_admin_client.post(f"/tenant/{TENANT_ID}/gam/detect-network", json={"refresh_token": ""})
    assert response.status_code == 400
    google.assert_not_called()


def test_detect_network_with_a_blank_token_uses_the_stored_one(google, authenticated_admin_client):
    response = authenticated_admin_client.post(f"/tenant/{TENANT_ID}/gam/detect-network", json={"refresh_token": ""})
    assert response.status_code == 200, response.get_json()
    assert _token_google_was_given(google) == STORED_TOKEN


def test_detect_network_prefers_a_presented_token(google, authenticated_admin_client):
    response = authenticated_admin_client.post(
        f"/tenant/{TENANT_ID}/gam/detect-network", json={"refresh_token": PRESENTED_TOKEN}
    )
    assert response.status_code == 200, response.get_json()
    assert _token_google_was_given(google) == PRESENTED_TOKEN


def test_configure_with_a_blank_token_keeps_the_stored_one(gam_tenant, google, authenticated_admin_client):
    response = authenticated_admin_client.post(
        f"/tenant/{TENANT_ID}/gam/configure",
        json={"auth_method": "oauth", "network_code": NETWORK["networkCode"], "refresh_token": ""},
    )
    assert response.status_code == 200, response.get_json()
    session = gam_tenant.get_session()
    session.expire_all()
    stored = settings_of(gam, session.scalars(select(AdapterConfig).filter_by(tenant_id=TENANT_ID)).one())
    assert isinstance(stored.auth, OAuth)
    assert stored.auth.refresh_token.reveal() == STORED_TOKEN
