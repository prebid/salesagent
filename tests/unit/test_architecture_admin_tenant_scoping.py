"""Guard: every admin route is authorized by a check its decorator records, or is listed by name.

Scanning approach: walk the LIVE ``url_map`` (``iter_admin_routes``) rather than the source,
so a route is graded by whatever actually serves it — blueprint prefix, conditional
registration, module-local decorator spellings included. Each access decorator records the
check it enforces on the wrapper it returns (``access_checks``), so a route that loses its
decorator is reported on the next run.

Every view has one of five classes (``_access_class``):

- membership: ``require_tenant_access`` proves that the caller belongs to the tenant in the URL.
- API key: ``require_api_key_auth`` admits a machine caller, which has no user session to scope.
- super admin only: ``require_auth(admin_only=True)``, where the tenant is the subject of the
  action and not the caller's scope.
- session only: ``require_auth()`` proves a signed-in user and nothing about a tenant. That is
  how the four routes of #2203 leaked one tenant's revenue and catalogue to any logged-in
  user of another.
- none: the view carries no access decorator.

A rule that takes ``<tenant_id>`` needs one of the first three. ``EXEMPT`` holds the rules that
show none of them: a login entry point, or a route that should prove membership and does not
yet. The second kind names the issue that removes it, and the same number has to stand in a
``# FIXME(#n)`` above the route.

A rule without ``<tenant_id>`` passes with an API key or as super admin only. Membership is
refused there: ``require_tenant_access`` reads the tenant from the URL, so every call fails
without it. The two remaining classes need a row:

- ``PUBLIC`` names each rule whose view carries no access decorator. A ``Public`` row says what
  the route serves to a caller with no session. A ``BodyCheck`` row names the check that the
  view makes in its own body.
- ``SESSION_ONLY_ROUTES`` names each session-only rule. A ``SessionOnly`` row says why the route
  names no tenant. A ``BodyCheck`` row names the function that checks the tenant the view reads
  from the request.

The guard parses the view of each ``BodyCheck`` row. The row passes when the view tests the
session in an ``if`` or calls ``tenant_access_refusal``, itself or through the helper of its
module that the row names. That proves the check is made. It does not prove that the branch
refuses the caller.

``GET_WRITES`` names each GET-capable rule under ``require_tenant_access`` that is known to
write stored state, with the role floor its ``GET`` runs at and the issue that removes the
write or raises the floor. The guard derives the rows that ``log_admin_action`` audits on
``GET``, and it cannot see any other write.

In ``EXEMPT``, ``PUBLIC`` and ``SESSION_ONLY_ROUTES`` a new rule fails immediately, and a row
whose rule changed class, or is gone, fails as stale. ``GET_WRITES`` does the same for the rows
the guard derives. A row read by hand fails only when its rule is gone, stops accepting
``GET``, or runs at another floor. Each list may only shrink.

A view can also take the tenant from the query string or the body
(``request.args.get("tenant_id")``), where no URL argument scopes it. The source is scanned for
those reads: each such view calls ``tenant_access_refusal`` (directly or through a helper in
its module), or sits in ``REQUEST_TENANT_EXEMPT`` with the reason it checks some other way.
That set only shrinks too.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Container, Mapping
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from flask import Flask, session

from scripts.admin_routes import iter_admin_routes
from src.admin.auth_helpers import ApiKeyCheck, require_api_key_auth
from src.admin.utils.audit_decorator import audit_operations, log_admin_action
from src.admin.utils.helpers import (
    SessionCheck,
    TenantAccessCheck,
    access_checks,
    require_auth,
    require_tenant_access,
    tenant_access_refusal,
)
from src.core.database.models import UserRole
from tests.helpers.admin_session import admin_test_app
from tests.unit._architecture_helpers import (
    assert_violations_match_allowlist,
    called_function_names,
    parse_module,
    repo_root,
)

MEMBERSHIP = "membership"
API_KEY = "api key"
SUPER_ADMIN_ONLY = "super admin only"
SESSION_ONLY = "session only"


class LoginEntry(NamedTuple):
    """A login entry point: the caller has no session yet, by definition, so there is nothing to scope."""


class Debt(NamedTuple):
    """A route that should prove membership and does not yet. *issue* is the GitHub issue or PR that fixes it."""

    issue: int
    reason: str


_LOGIN_ENTRY = LoginEntry()

# (endpoint, rule) -> why nothing in its wrapper chain authorizes the caller. Only ever shrinks.
EXEMPT: dict[tuple[str, str], LoginEntry | Debt] = {
    ("auth.tenant_login", "/tenant/<tenant_id>/login"): _LOGIN_ENTRY,
    ("auth.tenant_google_auth", "/tenant/<tenant_id>/auth/google"): _LOGIN_ENTRY,
    ("oidc.login", "/auth/oidc/login/<tenant_id>"): _LOGIN_ENTRY,
}

_FIX_HINT = (
    "Put @require_tenant_access() directly under the @<bp>.route(...) line "
    "(src/admin/utils/helpers.py). A machine route takes its require_api_key_auth decorator and a super-admin "
    "action takes @require_auth(admin_only=True); the guard reads both from the view, so neither needs a row. "
    "Add a row to EXEMPT only for a login entry point (LoginEntry), or for a route that cannot be guarded in "
    "this change (Debt, with the issue that fixes it and a # FIXME(#n) above the route). EXEMPT only shrinks: a "
    "row whose route is now authorized is reported as stale and must be removed."
)


class Public(NamedTuple):
    """A route served to a caller with no session, by intent. *reason* says what it serves."""

    reason: str


class BodyCheck(NamedTuple):
    """A route whose view decides access in its own body.

    *check* is ``SESSION_TEST``, ``tenant_access_refusal``, or the helper of the view's module
    that makes one of them.
    """

    check: str


class SessionOnly(NamedTuple):
    """A route any signed-in user may call. *reason* says why it names no tenant."""

    reason: str


#: The check of a view that tests the session by hand, in an ``if``: ``"user" in session`` or its negation.
SESSION_TEST = '"user" in session'

_PROBE = Public("health probe: a fixed body, read by a load balancer with no session")
_SCHEMA = Public("the JSON Schema service: schemas of the AdCP responses and their index, fetched by clients")
_OAUTH_CALLBACK = Public(
    "the OAuth provider sends the browser here; the flow's state is in the session that started it"
)
_SIGNUP_ENTRY = Public("self-service signup entry: the caller has no session yet")
_SESSION_DECIDES = BodyCheck(SESSION_TEST)
_SIGNUP_SESSION = BodyCheck("_signup_session_refusal")
_QUERY_TENANT = BodyCheck("_tenant_refusal")

# (endpoint, rule) of every rule without <tenant_id> whose view carries no access decorator. Only ever shrinks.
PUBLIC: dict[tuple[str, str], Public | BodyCheck | LoginEntry] = {
    ("static", "/static/<path:filename>"): Public(
        "static assets, which the sign-in page loads before there is a session"
    ),
    ("api.api_health", "/api/health"): _PROBE,
    ("core.health", "/health"): _PROBE,
    ("core.health_config", "/health/config"): _PROBE,
    ("core.metrics", "/metrics"): Public("Prometheus scrape endpoint: the scraper holds no session"),
    ("schemas.schemas_root", "/schemas/"): _SCHEMA,
    ("schemas.list_versions", "/schemas/adcp/"): _SCHEMA,
    ("schemas.list_schemas", "/schemas/adcp/v2.4/"): _SCHEMA,
    ("schemas.list_schemas", "/schemas/adcp/v2.4/index.json"): _SCHEMA,
    ("schemas.get_schema", "/schemas/adcp/v2.4/<schema_name>.json"): _SCHEMA,
    ("schemas.schema_health", "/schemas/health"): Public(
        "health probe of the JSON Schema service: a status and a schema count"
    ),
    ("auth.login", "/login"): _LOGIN_ENTRY,
    ("auth.google_auth", "/auth/google"): _LOGIN_ENTRY,
    ("auth.logout", "/logout"): Public("sign-out: clears whatever session the caller holds"),
    ("auth.google_callback", "/auth/google/callback"): _OAUTH_CALLBACK,
    ("auth.gam_callback", "/auth/gam/callback"): _OAUTH_CALLBACK,
    ("oidc.callback", "/auth/oidc/callback"): _OAUTH_CALLBACK,
    ("public.landing", "/signup"): _SIGNUP_ENTRY,
    ("public.signup_start", "/signup/start"): _SIGNUP_ENTRY,
    ("core.index", "/"): _SESSION_DECIDES,
    ("core.admin_index", "/admin"): _SESSION_DECIDES,
    ("core.admin_index", "/admin/"): _SESSION_DECIDES,
    ("auth.select_tenant", "/auth/select-tenant"): _SESSION_DECIDES,
    ("public.signup_onboarding", "/signup/onboarding"): _SIGNUP_SESSION,
    ("public.provision_tenant", "/signup/provision"): _SIGNUP_SESSION,
    ("public.signup_complete", "/signup/complete"): BodyCheck("tenant_access_refusal"),
}

# (endpoint, rule) of every rule without <tenant_id> whose view carries require_auth() and nothing
# stronger. Only ever shrinks.
SESSION_ONLY_ROUTES: dict[tuple[str, str], BodyCheck | SessionOnly] = {
    ("format_search.search_formats", "/api/formats/search"): _QUERY_TENANT,
    ("format_search.list_all_formats", "/api/formats/list"): _QUERY_TENANT,
    ("format_search.list_creative_agents", "/api/formats/agents"): _QUERY_TENANT,
    ("format_search.get_format_templates", "/api/formats/templates"): SessionOnly(
        "a fixed table of format templates and standard sizes; it names no tenant"
    ),
    ("api.oauth_status", "/api/oauth/status"): SessionOnly(
        "whether the deployment's GAM OAuth client is configured, and the start of its client id; it names no tenant"
    ),
    ("api.gam_get_advertisers", "/api/gam/get-advertisers"): SessionOnly("a 501 placeholder that reads nothing"),
}

_LIST_ONLY_SHRINKS = (
    "The list only shrinks: a row whose route gained an access decorator, or is gone, is reported as stale and "
    "must be removed."
)

_PUBLIC_FIX_HINT = (
    "A new route takes an access decorator (src/admin/utils/helpers.py, src/admin/auth_helpers.py). Add a row to "
    "PUBLIC only for a route that serves a caller with no session by intent (Public, with what it serves; "
    "LoginEntry for a sign-in entry), or for one whose view decides in its own body (BodyCheck, naming "
    "SESSION_TEST, tenant_access_refusal, or the helper that makes one of them). " + _LIST_ONLY_SHRINKS
)

_SESSION_ONLY_FIX_HINT = (
    "require_auth() proves a signed-in user and nothing about a tenant. A route that acts on a tenant takes "
    "<tenant_id> in its path and @require_tenant_access(); a super-admin action takes "
    "@require_auth(admin_only=True). Add a row to SESSION_ONLY_ROUTES only for a route that names no tenant "
    "(SessionOnly, with the reason), or for one whose view checks the tenant it reads from the request "
    "(BodyCheck, naming tenant_access_refusal or the helper that calls it). " + _LIST_ONLY_SHRINKS
)

_BODY_CHECK_FIX_HINT = (
    "the view no longer makes the check its BodyCheck row names. A row names SESSION_TEST (an if on "
    '"user" in session), tenant_access_refusal, or a helper of the view\'s module that makes one of them. Give '
    "the route an access decorator and remove the row, or name the check the view makes."
)


class GetWrite(NamedTuple):
    """A GET-capable rule whose view writes stored state.

    *floor* is the tenant role its ``GET`` runs at, *issue* is the GitHub issue that removes
    the write or raises the floor, and *writes* says what it stores.
    """

    floor: UserRole
    issue: int
    writes: str


#: The issue for the audit row that ``log_admin_action`` writes when a form opens.
_AUDIT_ON_GET_ISSUE = 2589

_AUDIT_ROW_ON_GET = GetWrite(
    UserRole.VIEWER, _AUDIT_ON_GET_ISSUE, "an audit_logs row naming the form's operation, when the form opens"
)

# (endpoint, rule) of every GET-capable rule under require_tenant_access that is known to write
# stored state. A GET runs at the role the route passes to require_tenant_access, and skips the
# CSRF check. Where log_admin_action sits outside require_tenant_access (#2110), the audit row is
# written before the access check, so the floor is the view's and not the write's. The guard
# derives the audit-on-GET rows, the ones that cite #2589, from the mark log_admin_action records.
# It cannot see any other write: list_property_tags was read by hand, and #2861 tracks reading
# the other GET-capable routes. When #2589 stops the decorator writing on a safe method, that
# change deletes _audited_on_get and its rows. Only ever shrinks.
GET_WRITES: dict[tuple[str, str], GetWrite] = {
    ("accounts.create_account", "/tenant/<tenant_id>/accounts/create"): _AUDIT_ROW_ON_GET,
    ("accounts.edit_account", "/tenant/<tenant_id>/accounts/<account_id>/edit"): _AUDIT_ROW_ON_GET,
    ("creative_agents.add_creative_agent", "/tenant/<tenant_id>/creative-agents/add"): _AUDIT_ROW_ON_GET,
    ("creative_agents.edit_creative_agent", "/tenant/<tenant_id>/creative-agents/<int:agent_id>/edit"): (
        _AUDIT_ROW_ON_GET
    ),
    ("inventory_profiles.add_inventory_profile", "/tenant/<tenant_id>/inventory-profiles/add"): _AUDIT_ROW_ON_GET,
    ("inventory_profiles.edit_inventory_profile", "/tenant/<tenant_id>/inventory-profiles/<int:profile_id>/edit"): (
        _AUDIT_ROW_ON_GET
    ),
    ("policy.review_task", "/tenant/<tenant_id>/policy/review/<task_id>"): _AUDIT_ROW_ON_GET,
    ("principals.create_principal", "/tenant/<tenant_id>/principals/create"): _AUDIT_ROW_ON_GET,
    ("principals.edit_principal", "/tenant/<tenant_id>/principals/<principal_id>/edit"): _AUDIT_ROW_ON_GET,
    ("products.add_product", "/tenant/<tenant_id>/products/add"): _AUDIT_ROW_ON_GET,
    ("products.edit_product", "/tenant/<tenant_id>/products/<product_id>/edit"): _AUDIT_ROW_ON_GET,
    ("signals_agents.add_signals_agent", "/tenant/<tenant_id>/signals-agents/add"): _AUDIT_ROW_ON_GET,
    ("signals_agents.edit_signals_agent", "/tenant/<tenant_id>/signals-agents/<int:agent_id>/edit"): (
        _AUDIT_ROW_ON_GET
    ),
    ("authorized_properties.list_property_tags", "/tenant/<tenant_id>/property-tags"): GetWrite(
        UserRole.VIEWER, 2746, "the all_inventory property tag, when it is missing"
    ),
}

_GET_WRITE_FIX_HINT = (
    "log_admin_action writes its audit row on every method, so a view that shows a form on GET and saves it on "
    "POST records the operation when the form opens (#2589). Give the form and the save separate views, or add "
    "the rule to GET_WRITES as a row that cites #2589 (_AUDIT_ROW_ON_GET at the viewer floor). GET_WRITES only "
    "shrinks: a row whose view is no longer audited, or no longer accepts GET, is reported as stale and must be "
    "removed."
)

_MISSTATED_GET_WRITE_HINT = (
    "the row is not a GET-capable rule of the url_map, or its view does not record "
    "require_tenant_access(role=<the row's floor>). Correct the floor, or remove the row of a rule that is "
    "gone or no longer accepts GET."
)


def _access_class(view: Callable[..., Any]) -> str | None:
    """The class of *view*, read from the access checks its decorators recorded, or None when it has none.

    Membership decides wherever it sits in the chain, then an API key, then super admin. A view
    whose only checks are ``require_auth()`` is session only: a signed-in user, and nothing
    about a tenant.
    """
    checks = access_checks(view)
    kinds = {type(check) for check in checks}
    if TenantAccessCheck in kinds:
        return MEMBERSHIP
    if ApiKeyCheck in kinds:
        return API_KEY
    if SessionCheck(admin_only=True) in checks:
        return SUPER_ADMIN_ONLY
    return SESSION_ONLY if SessionCheck in kinds else None


def _rules(app: Flask, *, names_tenant: bool, classes: Container[str | None]) -> set[tuple[str, str]]:
    """``(endpoint, rule)`` of every rule whose view's class is in *classes*.

    *names_tenant* selects the rules that take ``<tenant_id>``, or the rules that do not.

    Each rule is graded by its own view. ``Rule.__eq__`` compares the path alone, so testing
    membership in a list of guarded rules would pass an unguarded view that shares its path
    with a guarded one.
    """
    return {
        (route.endpoint, route.path)
        for route in iter_admin_routes(app)
        if ("tenant_id" in route.arguments) is names_tenant and _access_class(route.view) in classes
    }


def _unguarded(app: Flask) -> set[tuple[str, str]]:
    """``(endpoint, rule)`` of every ``<tenant_id>`` rule whose view does not authorize the caller for that tenant."""
    return _rules(app, names_tenant=True, classes={None, SESSION_ONLY})


def _tests_the_session(node: ast.AST) -> bool:
    """Whether *node* is the comparison ``"user" in session`` or ``"user" not in session``."""
    return (
        isinstance(node, ast.Compare)
        and isinstance(node.left, ast.Constant)
        and node.left.value == "user"
        and len(node.ops) == 1
        and isinstance(node.ops[0], (ast.In, ast.NotIn))
        and isinstance(node.comparators[0], ast.Name)
        and node.comparators[0].id == "session"
    )


#: The checks that decide access themselves. Any other name a row gives is a helper, and the guard reads it.
_DECIDING_CHECKS = frozenset({SESSION_TEST, "tenant_access_refusal"})


def _definition(view: Callable[..., Any]) -> ast.AST | None:
    """The parsed ``def`` of *view*'s own function, or None when there is none to read.

    Found in the function's file by the line its code starts on: the first decorator's line,
    or the ``def`` line of an undecorated function. A lambda has no ``def``, and a partial or a
    callable object has no code of its own. A decorator that does not use ``functools.wraps``
    hides the view: the guard then reads the wrapper.
    """
    code = getattr(inspect.unwrap(view), "__code__", None)
    if code is None:
        return None
    return next(
        (
            node
            for node in ast.walk(parse_module(Path(code.co_filename)))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)]) == code.co_firstlineno
        ),
        None,
    )


def _body_checks(view: Callable[..., Any]) -> set[str]:
    """What *view*'s own body checks: each function it calls, and ``SESSION_TEST`` for an ``if`` on the session."""
    definition = _definition(view)
    if definition is None:
        return set()
    tests_session = any(
        _tests_the_session(node)
        for branch in ast.walk(definition)
        if isinstance(branch, ast.If)
        for node in ast.walk(branch.test)
    )
    return called_function_names(definition) | ({SESSION_TEST} if tests_session else set())


# Ceiling: this proves that the view, or the helper it names, tests the session in an ``if`` or
# calls ``tenant_access_refusal``. It does not prove that the branch refuses the caller. #2736
# replaces these rows with a category the view declares and one hook enforces.
def _makes_check(view: Callable[..., Any], check: str) -> bool:
    """Whether *view*'s body makes *check*: a deciding check itself, or a helper of its module that makes one."""
    if check not in _body_checks(view):
        return False
    if check in _DECIDING_CHECKS:
        return True
    helper = inspect.unwrap(view).__globals__.get(check)
    return callable(helper) and not _DECIDING_CHECKS.isdisjoint(_body_checks(helper))


def _unproven_body_checks(app: Flask, rows: Mapping[tuple[str, str], object]) -> set[tuple[str, str]]:
    """``(endpoint, rule)`` of every ``BodyCheck`` row in *rows* whose view does not make the check the row names."""
    return {
        key
        for key, row in rows.items()
        if isinstance(row, BodyCheck) and not _makes_check(app.view_functions[key[0]], row.check)
    }


def _audited_on_get(app: Flask) -> set[tuple[str, str]]:
    """``(endpoint, rule)`` of every GET-capable rule whose view ``log_admin_action`` audits.

    The decorator writes its row on every method, and only when the URL names a tenant.
    """
    return {
        (route.endpoint, route.path)
        for route in iter_admin_routes(app)
        if "GET" in route.methods and "tenant_id" in route.arguments and audit_operations(route.view)
    }


def _misstated_get_writes(app: Flask, rows: Mapping[tuple[str, str], GetWrite]) -> set[tuple[str, str]]:
    """``(endpoint, rule)`` of every row in *rows* that is no GET-capable rule, or whose ``GET`` runs at another floor.

    A ``GET`` runs at the role the route passes to ``require_tenant_access`` (``role_permits``).
    """
    recorded = {
        (route.endpoint, route.path): access_checks(route.view)
        for route in iter_admin_routes(app)
        if "GET" in route.methods
    }
    return {key for key, row in rows.items() if TenantAccessCheck(role=row.floor) not in recorded.get(key, ())}


@pytest.fixture(scope="module")
def app() -> Flask:
    return admin_test_app()


def test_detector_recognises_each_decorator_and_nothing_else() -> None:
    """A detector that matched every view would report zero violations — grade it first."""

    def view(tenant_id: str) -> None:
        return None

    api_key = require_api_key_auth(setting="sync_api_key", config_key="sync_api_key", header="X-API-Key")

    assert _access_class(require_tenant_access()(view)) == MEMBERSHIP
    assert _access_class(require_auth()(require_tenant_access()(view))) == MEMBERSHIP
    assert _access_class(api_key(view)) == API_KEY
    assert _access_class(require_auth(admin_only=True)(view)) == SUPER_ADMIN_ONLY
    # A logged-in user is not a member, and not a super admin either.
    assert _access_class(require_auth()(view)) == SESSION_ONLY
    assert _access_class(view) is None


def test_an_undecorated_rule_without_a_tenant_is_reported() -> None:
    """The shape the guard could not see: no <tenant_id>, no decorator, no tenant key read from the request."""
    app = Flask(__name__, static_folder=None)
    app.add_url_rule("/thing", "thing", lambda: "")
    app.add_url_rule("/session", "session", require_auth()(lambda: ""))
    app.add_url_rule("/operator", "operator", require_auth(admin_only=True)(lambda: ""))

    assert _rules(app, names_tenant=False, classes={None}) == {("thing", "/thing")}
    assert _rules(app, names_tenant=False, classes={SESSION_ONLY}) == {("session", "/session")}


def test_a_membership_check_under_another_decorator_is_reported_without_a_tenant() -> None:
    """Membership is read wherever it sits in the chain: without <tenant_id> every call to it fails."""
    app = Flask(__name__, static_folder=None)
    app.add_url_rule("/operator", "operator", require_auth(admin_only=True)(require_tenant_access()(lambda: "")))

    assert _rules(app, names_tenant=False, classes={MEMBERSHIP}) == {("operator", "/operator")}


def test_an_unguarded_view_on_a_guarded_path_is_reported() -> None:
    """Each rule is graded by its own view: a path with one guarded view can still carry an unguarded one."""
    app = Flask(__name__)
    path = "/tenant/<tenant_id>/thing"
    app.add_url_rule(path, "read", require_tenant_access()(lambda tenant_id: ""), methods=["GET"])
    app.add_url_rule(path, "write", lambda tenant_id: "", methods=["PUT"])

    assert _unguarded(app) == {("write", path)}


def test_every_tenant_rule_is_authorized_or_is_exempt(app: Flask) -> None:
    seen = {_access_class(route.view) for route in iter_admin_routes(app)}
    assert seen >= {MEMBERSHIP, API_KEY, SUPER_ADMIN_ONLY}, (
        f"non-vacuity: the url_map walk found only {sorted(map(str, seen))}; a detector that finds no rule "
        f"of its kind is not reading the wrapper chain"
    )

    assert_violations_match_allowlist(_unguarded(app), set(EXEMPT), fix_hint=_FIX_HINT)


def test_every_debt_row_is_cited_at_its_route(app: Flask) -> None:
    """A debt row and the ``# FIXME(#n)`` above its route state one fact; this is what keeps them one."""
    uncited = sorted(
        f"{endpoint}: no '# FIXME(#{row.issue})' above the route"
        for (endpoint, _rule), row in EXEMPT.items()
        if isinstance(row, Debt)
        and f"FIXME(#{row.issue})" not in (inspect.getcomments(inspect.unwrap(app.view_functions[endpoint])) or "")
    )

    assert uncited == []


def test_a_membership_check_is_only_on_a_rule_that_names_the_tenant(app: Flask) -> None:
    """``require_tenant_access`` reads ``tenant_id`` from the URL, so on a rule without it every call fails."""
    assert _rules(app, names_tenant=False, classes={MEMBERSHIP}) == set()


def _view_testing_the_session() -> str:
    if "user" not in session:
        return "login"
    return ""


def _view_checking_nothing() -> str:
    return ""


def _helper_testing_the_session() -> str | None:
    if "user" not in session:
        return "login"
    return None


def _helper_checking_nothing() -> str | None:
    return None


def _view_trusting_a_helper() -> str:
    return _helper_testing_the_session() or ""


def _view_trusting_an_empty_helper() -> str:
    return _helper_checking_nothing() or ""


def test_a_body_check_row_names_a_check_the_view_makes() -> None:
    def refuses_by_call() -> object:
        if (refusal := tenant_access_refusal("t")) is not None:
            return refusal
        return ""

    def refuses_by_session() -> str:
        if "user" not in session or "available_tenants" not in session:
            return "login"
        return ""

    def only_reports() -> str:
        return str("user" in session)

    def reports_inside_a_branch(verbose: bool = True) -> str:
        if verbose:
            return str("user" in session)
        return ""

    assert "tenant_access_refusal" in _body_checks(refuses_by_call)
    assert SESSION_TEST in _body_checks(refuses_by_session)
    # Only the CONDITION of an ``if`` decides: a comparison elsewhere reports (core.admin_index logs one).
    assert SESSION_TEST not in _body_checks(only_reports)
    assert SESSION_TEST not in _body_checks(reports_inside_a_branch)
    # A view with no function of its own to read (a partial, a callable object) proves nothing.
    assert _body_checks(partial(refuses_by_session)) == set()


def test_a_body_check_row_whose_view_lost_the_check_is_reported() -> None:
    app = Flask(__name__, static_folder=None)
    app.add_url_rule("/kept", "kept", _view_testing_the_session)
    app.add_url_rule("/lost", "lost", _view_checking_nothing)
    rows = {("kept", "/kept"): BodyCheck(SESSION_TEST), ("lost", "/lost"): BodyCheck(SESSION_TEST)}

    assert _unproven_body_checks(app, rows) == {("lost", "/lost")}


def test_a_body_check_row_naming_a_helper_is_proven_by_what_the_helper_checks() -> None:
    """A row may name a helper of the view's module. The guard reads the helper: a name alone proves nothing."""
    app = Flask(__name__, static_folder=None)
    app.add_url_rule("/kept", "kept", _view_trusting_a_helper)
    app.add_url_rule("/lost", "lost", _view_trusting_an_empty_helper)
    rows = {
        ("kept", "/kept"): BodyCheck("_helper_testing_the_session"),
        ("lost", "/lost"): BodyCheck("_helper_checking_nothing"),
    }

    assert _unproven_body_checks(app, rows) == {("lost", "/lost")}


def test_every_rule_without_a_tenant_is_authorized_or_is_listed(app: Flask) -> None:
    assert_violations_match_allowlist(
        _rules(app, names_tenant=False, classes={None}), set(PUBLIC), fix_hint=_PUBLIC_FIX_HINT
    )
    assert_violations_match_allowlist(
        _rules(app, names_tenant=False, classes={SESSION_ONLY}),
        set(SESSION_ONLY_ROUTES),
        fix_hint=_SESSION_ONLY_FIX_HINT,
    )
    unproven = _unproven_body_checks(app, PUBLIC | SESSION_ONLY_ROUTES)
    assert not unproven, f"{sorted(unproven)}: {_BODY_CHECK_FIX_HINT}"


def test_a_form_view_audited_on_get_is_reported() -> None:
    app = Flask(__name__, static_folder=None)
    audited = log_admin_action("edit_thing")
    app.add_url_rule("/tenant/<tenant_id>/form", "form", audited(lambda tenant_id: ""), methods=["GET", "POST"])
    app.add_url_rule("/tenant/<tenant_id>/save", "save", audited(lambda tenant_id: ""), methods=["POST"])
    # log_admin_action writes a row only when the URL names a tenant (core.create_tenant).
    app.add_url_rule("/form", "operator_form", audited(lambda: ""), methods=["GET", "POST"])

    assert _audited_on_get(app) == {("form", "/tenant/<tenant_id>/form")}


def test_a_get_write_row_states_the_floor_its_route_runs_at() -> None:
    app = Flask(__name__, static_folder=None)
    tags, save = "/tenant/<tenant_id>/tags", "/tenant/<tenant_id>/save"
    app.add_url_rule(tags, "tags", require_tenant_access()(lambda tenant_id: ""))
    app.add_url_rule(save, "save", require_tenant_access()(lambda tenant_id: ""), methods=["POST"])

    assert _misstated_get_writes(app, {("tags", tags): GetWrite(UserRole.VIEWER, 1, "x")}) == set()
    assert _misstated_get_writes(app, {("tags", tags): GetWrite(UserRole.ADMIN, 1, "x")}) == {("tags", tags)}
    assert _misstated_get_writes(app, {("save", save): GetWrite(UserRole.VIEWER, 1, "x")}) == {("save", save)}
    assert _misstated_get_writes(app, {("gone", "/gone"): GetWrite(UserRole.VIEWER, 1, "x")}) == {("gone", "/gone")}


def test_every_get_capable_rule_known_to_write_is_listed(app: Flask) -> None:
    audited = {key for key, row in GET_WRITES.items() if row.issue == _AUDIT_ON_GET_ISSUE}
    assert_violations_match_allowlist(_audited_on_get(app), audited, fix_hint=_GET_WRITE_FIX_HINT)
    misstated = _misstated_get_writes(app, GET_WRITES)
    assert not misstated, f"{sorted(misstated)}: {_MISSTATED_GET_WRITE_HINT}"


def test_the_admin_app_serves_no_debug_routes(app: Flask) -> None:
    """/debug/headers echoed every request header, the HttpOnly session cookie included, to anyone.

    A script injected into an admin page could read the cookie back from it. Debug routes
    belong on the FastAPI side, behind ``debug_routes_enabled``; the admin app has none.
    """
    debug_rules = [rule.rule for rule in app.url_map.iter_rules() if rule.rule.startswith("/debug")]
    assert debug_rules == []
    assert app.test_client().get("/debug/headers").status_code == 404


# --- the tenant taken from the query string or the body ------------------------------------

#: (module, view) of the views that read a tenant id from the request and check it some
#: other way, each with the reason. Only ever shrinks.
REQUEST_TENANT_EXEMPT: dict[tuple[str, str], str] = {
    ("src/admin/blueprints/auth.py", "select_tenant"): (
        "accepts only a tenant listed in the session's own available_tenants, set at sign-in"
    ),
}

_REQUEST_SOURCES = {"args", "form", "values", "json"}

#: Request keys that name a tenant.
_TENANT_KEYS = {"tenant_id", "tenant", "tid"}

_REQUEST_TENANT_FIX_HINT = (
    "A view that reads the tenant id from the query string or the body calls "
    "tenant_access_refusal(tenant_id) (src/admin/utils/helpers.py) before using it, and returns the refusal "
    "when there is one. REQUEST_TENANT_EXEMPT only shrinks: a row whose view now checks access, or is gone, "
    "is reported as stale and must be removed."
)


def _is_request_source(node: ast.AST, aliases: set[str]) -> bool:
    """``request.args/form/values/json``, ``request.get_json(...)``, a name bound to one, or ``x or {}`` of those."""
    if isinstance(node, ast.BoolOp):
        return any(_is_request_source(value, aliases) for value in node.values)
    if isinstance(node, ast.Name):
        return node.id in aliases
    if isinstance(node, ast.Call):
        return ast.unparse(node.func) == "request.get_json"
    source = ast.unparse(node)
    return source.startswith("request.") and source.split(".", 1)[1] in _REQUEST_SOURCES


def _request_aliases(function: ast.AST) -> set[str]:
    """Names the function binds to the request's parameters or body (``data = request.get_json() or {}``)."""
    aliases: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and _is_request_source(node.value, aliases):
            aliases.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return aliases


def _reads_request_tenant_id(function: ast.AST) -> bool:
    """Whether *function* reads a tenant key from the request's parameters or body, directly or through a local name."""
    aliases = _request_aliases(function)
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            target, key = node.func.value, node.args[0] if node.args else None
        elif isinstance(node, ast.Subscript):
            target, key = node.value, node.slice
        else:
            continue
        if isinstance(key, ast.Constant) and key.value in _TENANT_KEYS and _is_request_source(target, aliases):
            return True
    return False


def request_tenant_views_without_access_check(sources: dict[str, str]) -> set[tuple[str, str]]:
    """``(module, view)`` of every route view that reads a tenant id from the request and never checks access to it.

    A view checks access when it carries ``require_tenant_access``, or calls
    ``tenant_access_refusal`` itself or through a function of its module that does
    (``format_search`` reads the id in the view and checks it in a helper).
    """
    found: set[tuple[str, str]] = set()
    for path, source in sources.items():
        tree = ast.parse(source)
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        checkers = {n.name for n in functions if "tenant_access_refusal" in called_function_names(n)} | {
            "tenant_access_refusal"
        }
        for node in functions:
            if not any(".route(" in ast.unparse(d) for d in node.decorator_list):
                continue
            decorators = {ast.unparse(d).split("(", 1)[0] for d in node.decorator_list}
            if "require_tenant_access" in decorators or called_function_names(node) & checkers:
                continue
            if _reads_request_tenant_id(node):
                found.add((path, node.name))
    return found


def _admin_sources() -> dict[str, str]:
    root = repo_root()
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((root / "src" / "admin").rglob("*.py"))
        if "tests" not in p.relative_to(root).parts
    }


def test_a_view_taking_the_tenant_from_the_request_checks_access_to_it() -> None:
    assert_violations_match_allowlist(
        request_tenant_views_without_access_check(_admin_sources()),
        set(REQUEST_TENANT_EXEMPT),
        fix_hint=_REQUEST_TENANT_FIX_HINT,
    )
