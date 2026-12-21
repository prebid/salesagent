"""GAM OAuth binds a refresh token only to the tenant the caller's own session authorized.

https://github.com/prebid/salesagent/issues/2205: ``GET /auth/gam/callback`` took the
tenant from the ``state`` query parameter when the session held none, so anyone who
completed a Google consent could name a victim tenant and replace its ad-server
credential. ``GET /auth/gam/authorize/<tenant_id>`` checked that the tenant existed,
not that the caller belonged to it.

Every denial is graded on what was persisted and on whether Google was asked to
exchange the code — a response-only assertion passes against the vulnerable code.
The session carries no super-admin key, so the caller's ``User`` row decides: a pass here
proves membership was checked.
"""

from urllib.parse import urlsplit

import pytest

from src.admin.blueprints import auth as auth_view
from src.core.database.models import Tenant
from src.services.google_oauth_client import GoogleTokenResponse
from tests.factories import TenantFactory, UserFactory
from tests.helpers.admin_session import user_session
from tests.integration.gam_oauth_helpers import AUTH_CODE, authorize, callback, persisted, start_flow

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REFRESH_TOKEN = "1//refresh-token-from-google"
# No ``adapter_config`` row (the tenants below are made with none), so no adapter type and no token.
_UNTOUCHED = (None, False, None)


@pytest.fixture
def token_exchange(monkeypatch) -> list[str]:
    """Stand in for Google's token endpoint; returns the list of codes it was handed."""
    codes: list[str] = []

    def exchange(code: str, **_: str) -> GoogleTokenResponse:
        codes.append(code)
        return GoogleTokenResponse(refresh_token=_REFRESH_TOKEN)

    monkeypatch.setattr(auth_view, "exchange_authorization_code", exchange)
    return codes


@pytest.fixture
def own_tenant(bound_factory_session) -> Tenant:
    return TenantFactory(adapter_config=None)


@pytest.fixture
def other_tenant(bound_factory_session) -> Tenant:
    return TenantFactory(adapter_config=None)


@pytest.fixture
def member(own_tenant):
    """An active admin of ``own_tenant`` and of nothing else."""
    return UserFactory(tenant=own_tenant, role="admin")


# --- /auth/gam/authorize/<tenant_id> -----------------------------------------------------


def test_authorize_without_a_session_is_sent_to_login(admin_client, own_tenant, gam_oauth_configured):
    """AC4: an anonymous caller is not started on the flow."""
    response = authorize(admin_client, own_tenant.tenant_id)

    assert response.status_code == 302
    assert urlsplit(response.headers["Location"]).path == f"/tenant/{own_tenant.tenant_id}/login"


def test_authorize_by_a_non_member_is_forbidden(admin_client, member, other_tenant, gam_oauth_configured):
    """AC4: being logged in somewhere is not membership in the tenant named by the URL."""
    user_session(admin_client, member)

    assert authorize(admin_client, other_tenant.tenant_id).status_code == 403


# --- /auth/gam/callback ------------------------------------------------------------------


@pytest.mark.parametrize("script_root", ["", "/admin"])
def test_member_connects_gam_with_the_state_it_was_issued(
    admin_client, member, own_tenant, gam_oauth_configured, token_exchange, bound_factory_session, script_root
):
    """AC5: authorize, come back with the state Google echoes, and the token is stored."""
    user_session(admin_client, member)
    state = start_flow(admin_client, own_tenant.tenant_id, script_root=script_root)

    response = callback(admin_client, state, script_root=script_root)

    assert urlsplit(response.headers["Location"]).path == f"{script_root}/tenant/{own_tenant.tenant_id}/settings"
    assert token_exchange == [AUTH_CODE]
    assert persisted(bound_factory_session, own_tenant.tenant_id) == ("google_ad_manager", True, _REFRESH_TOKEN)


def test_member_connects_gam_and_the_tenants_record_keeps_its_ad_server(
    admin_client, member, own_tenant, gam_oauth_configured, token_exchange, bound_factory_session
):
    """GAM sign-in never changes the tenant's ad server, and stores no token on another adapter's record.

    A tenant that runs the mock keeps running it until its operator switches the ad server, as
    on main (owner ruling 2026-12-15); the callback creates a GAM record only for a tenant
    with none, which the test above grades. A record holds one adapter's settings, so the
    callback refuses to write GAM's token to the mock's record (``AnotherAdServerChosen``).
    """
    from tests.factories import AdapterConfigFactory

    AdapterConfigFactory(tenant=own_tenant, adapter_type="mock")
    user_session(admin_client, member)
    state = start_flow(admin_client, own_tenant.tenant_id)

    callback(admin_client, state)

    assert token_exchange == [AUTH_CODE]
    assert persisted(bound_factory_session, own_tenant.tenant_id) == ("mock", True, None)


def test_each_flow_is_issued_a_fresh_unguessable_state(admin_client, member, own_tenant, gam_oauth_configured):
    """Pins that ``state`` is random: a constant would pass every other test here.

    With a predictable ``state``, a callback carrying someone else's authorization
    code is accepted in any member session that has started the flow.
    """
    user_session(admin_client, member)

    first = start_flow(admin_client, own_tenant.tenant_id)
    second = start_flow(admin_client, own_tenant.tenant_id)

    assert first != second
    assert own_tenant.tenant_id not in (first, second)


@pytest.mark.parametrize("named", ["own", "other"], ids=["own tenant id", "other tenant id"])
def test_callback_without_a_started_flow_writes_nothing(
    named, admin_client, member, own_tenant, other_tenant, gam_oauth_configured, token_exchange, bound_factory_session
):
    """AC1: a logged-in member who never started the flow names a tenant in ``state``.

    A victim's tenant is the attack in the ticket. The member's own tenant is the
    login-CSRF variant: with no issued state to compare against, membership alone
    must not let ``state`` supply the tenant.
    """
    user_session(admin_client, member)

    callback(admin_client, {"own": own_tenant, "other": other_tenant}[named].tenant_id)

    assert persisted(bound_factory_session, own_tenant.tenant_id) == _UNTOUCHED
    assert persisted(bound_factory_session, other_tenant.tenant_id) == _UNTOUCHED
    assert token_exchange == []


@pytest.mark.parametrize("forged", ["own", "other"], ids=["own tenant id", "other tenant id"])
def test_callback_with_a_state_the_session_was_not_issued_writes_nothing(
    forged, admin_client, member, own_tenant, other_tenant, gam_oauth_configured, token_exchange, bound_factory_session
):
    """AC3: ``state`` is compared with the issued value, never read as a tenant id.

    The session did start the flow for ``own_tenant``; what comes back is a tenant
    id in place of the issued state — the member's own (guessable) or a victim's.
    Neither may bind a token to either tenant.
    """
    user_session(admin_client, member)
    start_flow(admin_client, own_tenant.tenant_id)

    callback(admin_client, {"own": own_tenant, "other": other_tenant}[forged].tenant_id)

    assert persisted(bound_factory_session, own_tenant.tenant_id) == _UNTOUCHED
    assert persisted(bound_factory_session, other_tenant.tenant_id) == _UNTOUCHED
    assert token_exchange == []


def test_callback_without_a_session_writes_nothing(
    admin_client, member, own_tenant, gam_oauth_configured, token_exchange, bound_factory_session
):
    """AC2: a state genuinely issued to a member is worthless without that member's session."""
    user_session(admin_client, member)
    state = start_flow(admin_client, own_tenant.tenant_id)

    callback(admin_client.application.test_client(), state)

    assert persisted(bound_factory_session, own_tenant.tenant_id) == _UNTOUCHED
    assert token_exchange == []
