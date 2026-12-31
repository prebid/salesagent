"""Registered admin destinations after real saves and error paths."""

import pytest

from tests.harness._base import BareIntegrationEnv
from tests.harness.admin_client import BROWSER_PAGE_HEADERS
from tests.helpers.admin_session import admin_auth_session, user_session
from tests.integration.gam_oauth_helpers import authorize, callback, persisted, point_google_token_url_at, start_flow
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
    user_session(client, user)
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
def test_deactivation_message_is_shown_when_google_sign_in_is_configured(admin_env, monkeypatch, script_root):
    from src.core.config import get_settings

    env, client, tenant = admin_env
    auth = get_settings().auth
    monkeypatch.setattr(auth, "google_client_id", "deployment-client.apps.googleusercontent.com")
    monkeypatch.setattr(auth, "google_client_secret", "deployment-client-secret")

    response = client.post(
        f"/tenant/{tenant.tenant_id}/deactivate",
        data={"confirm_name": tenant.name},
        headers=BROWSER_PAGE_HEADERS,
        environ_overrides={"SCRIPT_NAME": script_root},
    )
    assert response.status_code == 302
    page = client.get(
        response.headers["Location"].removeprefix(script_root), environ_overrides={"SCRIPT_NAME": script_root}
    )

    env.get_session().refresh(tenant)
    assert not tenant.is_active
    assert page.status_code == 200, page.headers.get("Location")
    assert "has been deactivated" in page.get_data(as_text=True)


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
    user_session(client, user)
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


#: What the local stand-in for a token endpoint answers: a page, not the JSON object
#: Authlib parses, so the exchange fails in a way no callback expects.
NOT_A_TOKEN_RESPONSE = b"<html>not a token response</html>"


def error_page_back_link(response, script_root: str, path: str) -> bool:
    return f'<a href="{script_root}{path}" class="btn btn-primary">' in response.get_data(as_text=True)


def trust_local_origin_from_authlib(monkeypatch) -> None:
    """Let Authlib's ``requests`` session verify the local TLS origin; it reads its own CA variable."""
    from tests.helpers.tls_material import load_gen_test_tls

    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(load_gen_test_tls().COMBINED_CERT))


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_google_callback_error_page_links_back_to_the_tenant_login(
    admin_env, local_origin_tls, monkeypatch, script_root
):
    """A sign-in started from a tenant's login keeps that tenant, and does not send the operator back to Google."""
    from urllib.parse import parse_qs, urlsplit

    from authlib.integrations.flask_client import OAuth

    _, client, tenant = admin_env
    tenant_id = tenant.tenant_id
    # The deployment's own sign-in client, as init_oauth registers it, with Google's token
    # endpoint at the local origin. Registering writes app.extensions: give it a copy.
    monkeypatch.setattr(client.application, "extensions", dict(client.application.extensions))
    oauth = OAuth(client.application)
    oauth.register(
        name="google",
        overwrite=True,
        client_id="deployment-client.apps.googleusercontent.com",
        client_secret="deployment-client-secret",
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        access_token_url=f"{local_origin_tls.base_url}/token",
        client_kwargs={"scope": "openid email profile"},
    )
    monkeypatch.setattr(client.application, "oauth", oauth, raising=False)
    trust_local_origin_from_authlib(monkeypatch)
    local_origin_tls.respond_with(200, body=NOT_A_TOKEN_RESPONSE, content_type="text/html")
    with client.session_transaction() as session:
        session.clear()

    started = client.get(f"/tenant/{tenant_id}/auth/google", environ_overrides={"SCRIPT_NAME": script_root})
    assert started.status_code == 302
    location = urlsplit(started.headers["Location"])
    assert location.netloc == "accounts.google.com", location.geturl()
    response = client.get(
        "/auth/google/callback",
        query_string={"code": "4/authorization-code", "state": parse_qs(location.query)["state"][0]},
        headers=BROWSER_PAGE_HEADERS,
        environ_overrides={"SCRIPT_NAME": script_root},
    )

    assert local_origin_tls.hits == 1
    assert response.status_code == 500
    assert error_page_back_link(response, script_root, f"/tenant/{tenant_id}/login?logged_out=1")


def start_tenant_sso(client, tenant, local_origin_tls, script_root: str, *, is_test: bool) -> str:
    """Start the tenant's SSO test (as its admin) or sign-in; return the ``state`` sent to the provider.

    The provider is the local origin: its discovery document names it as the token
    endpoint, and the token exchange gets a page back.
    """
    import json
    from urllib.parse import parse_qs, urlsplit

    from tests.factories import TenantAuthConfigFactory, UserFactory
    from tests.helpers.local_http_origin import responds

    TenantAuthConfigFactory(
        tenant=tenant,
        oidc_enabled=True,
        oidc_discovery_url=f"{local_origin_tls.base_url}/.well-known/openid-configuration",
    )
    discovery = json.dumps(
        {
            "issuer": local_origin_tls.base_url,
            "authorization_endpoint": "https://idp.example/authorize",
            "token_endpoint": f"{local_origin_tls.base_url}/token",
        }
    ).encode()
    # The start and the callback each build a client that reads discovery once; then the exchange.
    local_origin_tls.respond_in_sequence(
        [responds(200, body=discovery), responds(200, body=discovery), responds(200, body=NOT_A_TOKEN_RESPONSE)]
    )
    with client.session_transaction() as session:
        session.clear()
    if is_test:
        user_session(client, UserFactory(tenant=tenant, role="admin"))
        started = client.post(f"/auth/oidc/test/{tenant.tenant_id}", environ_overrides={"SCRIPT_NAME": script_root})
    else:
        started = client.get(f"/auth/oidc/login/{tenant.tenant_id}", environ_overrides={"SCRIPT_NAME": script_root})
    assert started.status_code == 302
    location = urlsplit(started.headers["Location"])
    assert location.netloc == "idp.example", location.geturl()
    return parse_qs(location.query)["state"][0]


@pytest.mark.requires_db
@pytest.mark.parametrize("script_root", ["", "/admin"])
@pytest.mark.parametrize("is_test", [True, False], ids=["sso-test", "sso-sign-in"])
def test_oidc_callback_error_page_links_back_to_where_the_flow_started(
    admin_env, local_origin_tls, monkeypatch, script_root, is_test
):
    """An SSO test goes back to the tenant's settings; a sign-in to the login page, without restarting SSO."""
    _, client, tenant = admin_env
    tenant_id = tenant.tenant_id
    trust_local_origin_from_authlib(monkeypatch)
    state = start_tenant_sso(client, tenant, local_origin_tls, script_root, is_test=is_test)

    response = client.get(
        "/auth/oidc/callback",
        query_string={"code": "idp-authorization-code", "state": state},
        headers=BROWSER_PAGE_HEADERS,
        environ_overrides={"SCRIPT_NAME": script_root},
    )

    assert local_origin_tls.paths[-1] == "/token"
    assert response.status_code == 500
    back = f"/tenant/{tenant_id}/settings" if is_test else "/login?logged_out=1"
    assert error_page_back_link(response, script_root, back)
