"""Registered admin destinations after real saves and error paths."""

import pytest

from tests.harness._base import BareIntegrationEnv
from tests.harness.admin_client import BROWSER_PAGE_HEADERS
from tests.helpers.admin_session import admin_auth_session
from tests.integration.gam_oauth_helpers import (
    authorize,
    callback,
    log_in,
    persisted,
    point_google_token_url_at,
    start_flow,
)
from tests.integration.property_list_helpers import allow_local_origin

BEFORE = ("Before", "before")
AFTER = ("After", "after")


def saved(env, tenant) -> tuple[str, str]:
    """Read the tenant state after the form request commits."""
    env.get_session().refresh(tenant)
    return tenant.name, tenant.subdomain


def assert_redirects_to(client, response, path, script_root):
    """Follow the exact Location under the request's admin mount."""
    from urllib.parse import urlsplit

    assert response.status_code == 302
    assert response.headers["Location"] == f"{script_root}{path}"
    destination = urlsplit(response.headers["Location"]).path.removeprefix(script_root) or "/"
    page = client.get(destination, base_url="https://localhost", environ_overrides={"SCRIPT_NAME": script_root})
    assert page.status_code == 200


def prepare_gam_callback_as_admin(client, tenant, local_origin_tls, monkeypatch):
    """Log in a fresh tenant admin and send Google's token exchange to the local origin."""
    from tests.factories import UserFactory

    user = UserFactory(tenant=tenant, role="admin")
    with client.session_transaction() as session:
        session.clear()
    log_in(client, user)
    allow_local_origin(monkeypatch)
    point_google_token_url_at(local_origin_tls, monkeypatch)


@pytest.fixture
def admin_env(integration_db, monkeypatch, admin_client):
    from src.core.config import get_settings

    monkeypatch.setattr(get_settings().runtime, "adcp_multi_tenant", True)
    with BareIntegrationEnv() as env:
        tenant, _ = env.setup_default_data(name=BEFORE[0], subdomain=BEFORE[1])
        admin_auth_session(admin_client, tenant.tenant_id)
        yield env, admin_client, tenant


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
@pytest.mark.parametrize("valid", [True, False])
def test_tenant_save_redirect_and_persistence(admin_env, script_root, valid):
    env, client, tenant = admin_env
    tenant_id = tenant.tenant_id
    response = client.post(
        f"/tenant/{tenant_id}/update",
        data={"name": AFTER[0] if valid else "", "subdomain": AFTER[1]},
        base_url="https://localhost",
        environ_overrides={"SCRIPT_NAME": script_root},
    )
    assert saved(env, tenant) == (AFTER if valid else BEFORE)
    assert_redirects_to(client, response, f"/tenant/{tenant_id}/settings", script_root)


@pytest.mark.requires_db
def test_anonymous_save_cannot_write(admin_env):
    env, client, tenant = admin_env
    with client.session_transaction() as session:
        session.clear()
    response = client.post(
        f"/tenant/{tenant.tenant_id}/update",
        data={"name": AFTER[0], "subdomain": AFTER[1]},
        headers=BROWSER_PAGE_HEADERS,
    )
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert saved(env, tenant) == BEFORE


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_platform_settings_redirect(admin_env, script_root):
    _, client, _ = admin_env
    response = client.post("/settings/update", environ_overrides={"SCRIPT_NAME": script_root})
    assert_redirects_to(client, response, "/settings", script_root)


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
@pytest.mark.parametrize("gam_oauth_configured", [False], indirect=True)
def test_unconfigured_gam_returns_to_tenant_settings(admin_env, script_root, gam_oauth_configured):
    _, client, tenant = admin_env
    response = authorize(client, tenant.tenant_id, script_root=script_root)
    assert_redirects_to(client, response, f"/tenant/{tenant.tenant_id}/settings", script_root)


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
@pytest.mark.parametrize(
    "status,body,saved_token",
    [
        (200, b'{"access_token":"short-lived"}', None),
    ],
    ids=["missing-refresh-token"],
)
def test_gam_callback_redirect_and_persistence(
    admin_env, local_origin_tls, gam_oauth_configured, monkeypatch, script_root, status, body, saved_token
):
    env, client, tenant = admin_env
    tenant_id = tenant.tenant_id
    prepare_gam_callback_as_admin(client, tenant, local_origin_tls, monkeypatch)
    local_origin_tls.respond_with(status, body=body)

    before = persisted(env.get_session(), tenant_id)
    response = callback(client, start_flow(client, tenant_id, script_root=script_root), script_root=script_root)

    assert local_origin_tls.hits == 1
    assert persisted(env.get_session(), tenant_id) == before
    assert_redirects_to(client, response, f"/tenant/{tenant_id}/settings", script_root)


@pytest.mark.requires_db
@pytest.mark.parametrize(
    "suffix",
    [
        "authorized-properties",
        "property-tags",
    ],
)
@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_missing_property_tenant_returns_to_admin_entry(admin_env, suffix, script_root):
    _, client, _ = admin_env
    response = client.get(f"/tenant/missing/{suffix}", environ_overrides={"SCRIPT_NAME": script_root})
    assert_redirects_to(client, response, "/", script_root)


@pytest.mark.requires_db
def test_member_cannot_save_another_tenant(admin_env):
    from tests.factories import TenantFactory, UserFactory

    env, client, tenant = admin_env
    own_tenant = TenantFactory()
    user = UserFactory(tenant=own_tenant, role="admin", email="member@example.com")
    with client.session_transaction() as session:
        session.clear()
    log_in(client, user)
    response = client.post(
        f"/tenant/{tenant.tenant_id}/update",
        data={"name": AFTER[0], "subdomain": AFTER[1]},
        base_url="https://localhost",
    )
    assert response.status_code == 403
    assert saved(env, tenant) == BEFORE


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_error_page_links_home_under_the_admin_mount(admin_env, script_root):
    """A refusal with no same-site page to go back to renders error.html, whose home link keeps the admin's mount."""
    _, client, _ = admin_env
    response = client.post(
        "/create_tenant",
        data={
            "name": "Refused Host Seller",
            "subdomain": "refused_host_seller",
            "virtual_host": "https://refused-host.example/agent",
        },
        headers=BROWSER_PAGE_HEADERS,
        base_url="https://localhost",
        environ_overrides={"SCRIPT_NAME": script_root},
    )

    assert response.status_code == 400
    assert f'<a href="{script_root}/" class="btn btn-primary">' in response.get_data(as_text=True)


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_gam_callback_error_page_links_back_to_tenant_settings(
    admin_env, local_origin_tls, gam_oauth_configured, monkeypatch, script_root
):
    """A GAM callback that fails unexpectedly arrives from Google, so its error page links to the tenant's settings."""
    _, client, tenant = admin_env
    tenant_id = tenant.tenant_id
    prepare_gam_callback_as_admin(client, tenant, local_origin_tls, monkeypatch)
    # Google answers the exchange with a body that is not JSON, which nothing in the route expects.
    local_origin_tls.respond_with(200, body=b"<html>not a token response</html>")

    response = callback(client, start_flow(client, tenant_id, script_root=script_root), script_root=script_root)

    assert response.status_code == 500
    assert f'<a href="{script_root}/tenant/{tenant_id}/settings" class="btn btn-primary">' in response.get_data(
        as_text=True
    )
