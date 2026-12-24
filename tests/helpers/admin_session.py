"""Admin test-session helpers — the ONE module that states who an admin caller is.

Two clients need a session and neither needs a login route. Each has one writer, and both
writers REPLACE the session the client held:

* a Flask test client has its session dict written directly (:func:`state_flask_session`);
* an HTTP client against a running stack carries a session COOKIE, signed the way the
  server signs its own (:func:`state_http_session`).

What is stated is a payload: a super admin's (:func:`admin_session_payload`) or an ordinary
member's (:func:`member_session_payload`, or :func:`user_session_payload` for a member who
has a ``User`` row). :func:`admin_auth_session` and :func:`authenticate_http_session` state
the super admin's on their transport. On the Flask client, :func:`user_session` states a
member who has a ``User`` row, and :func:`tenant_user_session` one who has none.
:func:`no_configured_super_admins` is the other half of stating a member: it keeps the
deployment's own configuration from promoting that member.

Both replaced ``POST /test/auth`` — a composed-in login route that accepted a default
password and minted exactly this session. That route made the app under test a different
app from the deployed one (it was composed only under ``ADCP_AUTH_TEST_MODE``), which is
CLAUDE.md pattern 11 one frame up, at composition; and it made a suite's verdict depend on
whether the flag happened to be set, which is how two template tests came to pass on the CI
box and fail on a laptop. A test that needs an admin session now STATES one, and the
deployment has one fewer password path.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict
from unittest import mock

if TYPE_CHECKING:
    import requests
    from flask import Flask
    from flask.testing import FlaskClient

    from src.core.database.models import User

#: The secret the test stacks sign session cookies with. A deployment generates a random
#: one per process (``RuntimeSettings.flask_secret_key``), which is right for a deployment
#: and useless to a test on the other side of HTTP -- so the test stacks PIN it, as a literal
#: in ``docker-compose.e2e.yml``, and this is the same value. Not a credential: it signs
#: sessions for a throwaway stack, and a real deployment that sets it is choosing its own.
TEST_FLASK_SECRET_KEY = "adcp-test-stack-session-signing-key"


#: When a test session's super-admin answer was cached: far in the future, so it never ages
#: out during a run (production asks again once it is older than SUPER_ADMIN_RECHECK_SECONDS).
NEVER_STALE = 4102444800.0


class CachedSuperAdmin(TypedDict):
    """The keys ``is_super_admin()`` caches in the session."""

    is_super_admin: bool
    admin_email: str
    admin_checked_at: NotRequired[float]


class MemberSession(TypedDict):
    """The keys a production sign-in writes for a caller."""

    user: str
    user_name: str
    tenant_id: NotRequired[str]
    authenticated: NotRequired[bool]
    auth_method: NotRequired[str]


class SuperAdminSession(MemberSession, CachedSuperAdmin):
    """A deployment sign-in's keys, the role it records for a super admin, and the cached answer."""

    role: str


def cached_super_admin(email: str, *, checked_at: float | None = NEVER_STALE) -> CachedSuperAdmin:
    """The session keys ``is_super_admin()`` caches for *email* once it has found a super admin.

    ``is_super_admin()`` short-circuits on them, so recognising the caller costs no database
    round trip and no configured list: which is what lets a unit test use the real
    decorator, and an e2e scenario grant the role without touching the stack's settings.
    The answer is trusted for ``SUPER_ADMIN_RECHECK_SECONDS`` after *checked_at*; pass an
    older time to state a cached answer that production will ask again, or ``None`` for a
    session cached before the time was recorded.
    """
    keys: CachedSuperAdmin = {"is_super_admin": True, "admin_email": email}
    if checked_at is not None:
        keys["admin_checked_at"] = checked_at
    return keys


def admin_session_payload(
    tenant_id: str | None = None,
    *,
    email: str = "test@example.com",
    checked_at: float | None = NEVER_STALE,
) -> SuperAdminSession:
    """The session an authenticated super admin carries. ONE definition, both transports.

    It is the deployment sign-in's session (``google_callback`` in
    ``src/admin/blueprints/auth.py`` writes ``user``, ``user_name`` and, for a super admin,
    ``role``) plus the answer ``is_super_admin()`` caches (``cached_super_admin``), which is
    what makes the caller a super admin. *checked_at* is when that answer was cached.
    *tenant_id* is the tenant the session names; leave it out for a route that names none.

    It takes no ``auth_method``: a session from a tenant's SSO is never a super admin
    (``session_is_tenant_scoped``). An SSO sign-in is a member's, stated with
    :func:`user_session` on an active ``User`` row in that tenant.
    """
    return {
        **member_session_payload(email, tenant_id, auth_method=None),
        "role": "super_admin",
        **cached_super_admin(email, checked_at=checked_at),
    }


def member_session_payload(
    email: str, tenant_id: str | None = None, *, auth_method: str | None = "oidc"
) -> MemberSession:
    """The session a login writes for a caller who is NOT a super admin.

    ``user`` is a bare email, as both production logins write it: ``callback`` in
    ``src/admin/blueprints/oidc.py`` and ``google_callback`` in
    ``src/admin/blueprints/auth.py``. No super-admin key either, so in
    ``require_tenant_access`` the caller's ``User`` row in the requested tenant is the
    only thing that decides the outcome.

    The default is the OIDC login, which also records ``authenticated`` and
    ``auth_method``. Pass ``auth_method=None`` for a login that records neither, as the
    Google one does. *tenant_id* is the tenant the login was made against; leave it out
    for a session that names none.
    """
    payload: MemberSession = {"user": email, "user_name": email}
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    if auth_method is not None:
        payload["authenticated"] = True
        payload["auth_method"] = auth_method
    return payload


def admin_session_cookie(tenant_id: str, *, secret_key: str | None = None) -> str:
    """A signed Flask session cookie for an authenticated super admin.

    Signed with Flask's own ``SecureCookieSessionInterface``, so the format follows Flask
    rather than a hand-rolled copy of it: if Flask changes how it serializes a session,
    this changes with it and the tests keep working.

    *secret_key* defaults to :data:`TEST_FLASK_SECRET_KEY`, the value the test compose
    stacks set. The environment is not read: a key in the developer's ``.env`` is the
    developer's stack's, and the test stack does not take it either.
    """
    return sign_session(admin_session_payload(tenant_id), secret_key=secret_key)


def sign_session(payload: Mapping[str, object], *, secret_key: str | None = None) -> str:
    """*payload* as a Flask session cookie, signed the way the test stacks' server signs its own."""
    from flask import Flask
    from flask.sessions import SecureCookieSessionInterface

    app = Flask(__name__)
    app.secret_key = secret_key or TEST_FLASK_SECRET_KEY
    serializer = SecureCookieSessionInterface().get_signing_serializer(app)
    assert serializer is not None, "Flask refused to build a session serializer without a secret key"
    return serializer.dumps(dict(payload))


def authenticate_http_session(session: requests.Session, base_url: str, tenant_id: str) -> requests.Session:
    """Give a ``requests.Session`` an authenticated admin cookie, for any host.

    The HTTP-side twin of :func:`admin_auth_session`. Returns the session, so a caller can
    build and authenticate in one expression.

    NO DOMAIN IS SET, deliberately. ``http.cookiejar`` refuses to return a cookie whose
    domain was SPECIFIED and contains no dot, so pinning it to ``localhost`` -- or to a
    compose service name like ``proxy`` -- produces a cookie that is stored and then never
    sent, and the request arrives anonymous. Measured: with an explicit domain the admin
    page answered 302 and ``Cookie`` was absent from the request; without one it answered
    200. Leaving the domain unset lets the jar attach it to whatever host is asked, which
    is what every caller wants and the only form that works for a dotless host.

    *base_url* is still taken, because a caller naming the session's target reads better
    than one that does not, and because a future scheme- or host-specific rule belongs here.
    """
    state_http_session(session, admin_session_payload(tenant_id))
    return session


def state_http_session(session: requests.Session, payload: Mapping[str, object]) -> None:
    """State *payload* as a ``requests.Session``'s admin session, replacing the one it held.

    Every ``session`` cookie goes first, the one the server wrote under its own domain
    included: left in the jar, it would sit beside the stated one and the request would
    carry two sessions.
    """
    _drop_session_cookies(session)
    session.cookies.set("session", sign_session(payload), path="/")


def _drop_session_cookies(session: requests.Session, *, stated_only: bool = False) -> None:
    """Remove the jar's ``session`` cookies: every one, or only the domainless stated one."""
    for cookie in list(session.cookies):
        if cookie.name == "session" and not (stated_only and cookie.domain):
            session.cookies.clear(cookie.domain, cookie.path, cookie.name)


def drop_stated_session_cookie(session: requests.Session) -> None:
    """Remove the stated cookie once the SERVER has written a session of its own.

    Call this between a form POST and the GET that renders its flash.

    A flash lives ONLY in the session the server writes: it deserializes the stated cookie,
    adds ``_flashes``, and writes the whole thing back in a ``Set-Cookie`` carrying a domain
    (Flask sets no ``Domain``, so the jar records the request host). The stated cookie is
    domainless -- it has to be, see :func:`authenticate_http_session` -- so without this the
    jar holds two cookies named ``session`` and sends the stated one, which has no
    ``_flashes``: the page renders with no message.

    Dropping the stated cookie rather than matching its domain to the server's is
    deliberate: a cookie whose domain is set is NOT sent to a DOTLESS host, and the
    in-network stacks are reached at ``proxy`` and ``localhost``. Domainless is the only
    form that reaches every host, so the duplicate is what gets fixed.

    The server's cookie carries everything the stated one did, so the session survives the
    drop.
    """
    _drop_session_cookies(session, stated_only=True)


def admin_test_app() -> Flask:
    """The admin Flask app a test drives in process: ONE composition, every harness.

    Composed from the settings object the process already holds (``get_settings()``), so a
    deployment fact a Given patched onto that object -- production, say -- is the one the
    app is composed and served under. Left to itself ``create_app`` calls ``load_settings()``,
    which builds a fresh object from the environment and replaces the current one, dropping
    any such patch.

    ``TESTING`` makes Flask propagate a view's exception instead of rendering a 500, so a
    harness sees the failure where it happened. ``WTF_CSRF_ENABLED`` is off so a form post
    needs no token.
    """
    from src.admin.app import create_app
    from src.core.config import get_settings

    app = create_app(settings=get_settings())
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


def scratch_route_app(*rules: tuple[Any, ...]) -> Flask:
    """A bare Flask app serving *rules*, each ``(path, endpoint, view)`` or ``(path, endpoint, view, methods)``.

    For a test of something that reads a ``url_map`` (``scripts.admin_routes.iter_admin_routes``)
    and needs a few rules of its own, not the admin app's. ``static_folder=None`` because Flask
    otherwise adds its own ``static`` rule, which has no access decorator and no ``<tenant_id>``:
    a test that asserts the exact set of rules a reader reports would have to account for it.
    """
    from flask import Flask

    app = Flask(__name__, static_folder=None)
    for path, endpoint, view, *methods in rules:
        app.add_url_rule(path, endpoint, view, methods=methods[0] if methods else None)
    return app


def admin_blueprint_app(blueprint: Any, *, url_prefix: str | None = None) -> Any:
    """A Flask app serving *blueprint* alone, with the admin error handler ``create_app`` installs.

    For a test of one blueprint that needs none of the rest of the admin app. The handler is
    part of the composition because a route lets its failures escape to it: without it, a
    refusal would reach the test client as an exception instead of the answer production gives.
    """
    from flask import Flask

    from src.admin.utils.operator_errors import register_error_handler

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(blueprint, url_prefix=url_prefix)
    register_error_handler(app)
    return app


def state_flask_session(client: FlaskClient, payload: Mapping[str, object]) -> None:
    """State *payload* as a Flask test client's session, replacing the one it held.

    The in-process twin of :func:`state_http_session`. Cleared first: a key left over from
    the session before (``is_super_admin``, ``auth_method``) would make the caller someone
    the payload does not say it is.
    """
    with client.session_transaction() as session:
        session.clear()
        session.update(payload)


def tenant_user_session(
    client: FlaskClient, email: str, *, tenant_id: str | None = None, auth_method: str | None = None
) -> None:
    """Sign a Flask test client in as the ordinary tenant user *email*.

    The member payload (:func:`member_session_payload`): none of the super-admin keys
    :func:`admin_auth_session` writes, so ``require_tenant_access`` looks up the user's
    ``User`` row and applies its role. Use it to test what a tenant user may and may not
    do; a super admin passes every check and proves nothing there. *tenant_id* is the
    tenant the sign-in was made at. For a caller who has a ``User`` row, state the row
    with :func:`user_session`.
    """
    state_flask_session(client, member_session_payload(email, tenant_id, auth_method=auth_method))


def user_session_payload(user: User, *, auth_method: str | None = None) -> MemberSession:
    """The session *user*'s own sign-in writes, at the tenant its ``User`` row belongs to.

    The row is what ``require_tenant_access`` reads, so the session and the membership it
    is checked against come from one object. *auth_method* ``oidc`` states a sign-in
    through that tenant's SSO.
    """
    return member_session_payload(user.email, user.tenant_id, auth_method=auth_method)


def user_session(client: FlaskClient, user: User, *, auth_method: str | None = None) -> None:
    """Sign a Flask test client in as *user* (:func:`user_session_payload`)."""
    state_flask_session(client, user_session_payload(user, auth_method=auth_method))


def admin_auth_session(client: FlaskClient, tenant_id: str | None = None, *, email: str = "test@example.com") -> None:
    """State a super-admin session on a Flask test client.

    For a user of the tenant, use :func:`user_session` or :func:`tenant_user_session`.
    """
    state_flask_session(client, admin_session_payload(tenant_id, email=email))


@contextmanager
def no_configured_super_admins() -> Iterator[None]:
    """Empty the deployment's two super-admin lists for the block, so a stated member stays a member.

    ``is_super_admin`` waves through an address or a domain on either list, and a test's
    member lives at ``example.com``. Both are emptied on the live settings object, which the
    check reads on each request. The environment is loaded once, so removing the variables
    instead would only reach a process that had not built its settings yet.

    This governs the app in THIS process. A live stack's server reads its own settings.
    """
    from src.core.config import get_settings

    with mock.patch.multiple(get_settings().auth, super_admin_emails="", super_admin_domains=""):
        yield


def tenant_user_client(app: Any, email: str, *, auth_method: str | None = None) -> Any:
    """A new Flask test client for *app*, signed in as the ordinary tenant user *email*."""
    client = app.test_client()
    tenant_user_session(client, email, auth_method=auth_method)
    return client
