"""Drive the GAM OAuth connection flow on the admin test client the way a browser does.

Shared by the tenant-binding tests (https://github.com/prebid/salesagent/issues/2205)
and the egress test of the callback's Google-400 branch, so "a member starts the
flow and comes back with the state it was issued" is written once. Since #2205 the
callback denies anything else before it exchanges the code, so every test that
wants to reach the exchange has to arrive this way.

``log_in`` sets only ``session["user"]``. It sets neither ``test_user`` nor
``test_tenant_id``, which ``require_tenant_access`` accepts in test mode. A request
that passes did so on membership.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from tests.harness.admin_client import BROWSER_PAGE_HEADERS
from tests.helpers.admin_session import tenant_user_session

AUTH_CODE = "4/single-use-authorization-code"


def log_in(client, user) -> None:
    """Authenticate *client* as *user* with a plain session and no test-mode keys."""
    tenant_user_session(client, user.email)


def authorize(client, tenant_id: str, *, script_root: str = ""):
    return client.get(
        f"/auth/gam/authorize/{tenant_id}", headers=BROWSER_PAGE_HEADERS, environ_overrides={"SCRIPT_NAME": script_root}
    )


def start_flow(client, tenant_id: str, *, script_root: str = "") -> str:
    """Authorize for *tenant_id* and return the ``state`` that step sent to Google."""
    response = authorize(client, tenant_id, script_root=script_root)
    assert response.status_code == 302, response.status
    location = urlsplit(response.headers["Location"])
    assert location.netloc == "accounts.google.com", location.geturl()
    return parse_qs(location.query)["state"][0]


def callback(client, state: str, *, script_root: str = ""):
    return client.get(
        "/auth/gam/callback",
        query_string={"code": AUTH_CODE, "state": state},
        headers=BROWSER_PAGE_HEADERS,
        environ_overrides={"SCRIPT_NAME": script_root},
    )


def point_google_token_url_at(origin, monkeypatch) -> None:
    """Substitute the external Google token origin at its shared injection point."""
    from src.core.security.egress.destination import VendorConstant
    from src.services import google_oauth_client

    monkeypatch.setattr(google_oauth_client, "GOOGLE_TOKEN_URL", VendorConstant(url=f"{origin.base_url}/token"))


def persisted(session, tenant_id: str) -> tuple[str, bool, str | None]:
    """The persisted adapter type, row existence and refresh token for one tenant."""
    from src.adapters import gam
    from src.adapters.gam.settings import OAuth
    from src.core.adapter_factory import settings_of
    from src.core.database.models import AdapterConfig, Tenant

    session.expire_all()
    adapter_config = session.get(AdapterConfig, tenant_id)
    auth = settings_of(gam, adapter_config).auth if adapter_config and adapter_config.adapter_type == gam.ID else None
    return (
        session.get(Tenant, tenant_id).adapter_type,
        adapter_config is not None,
        auth.refresh_token.reveal() if isinstance(auth, OAuth) else None,
    )
