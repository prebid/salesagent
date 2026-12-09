"""Guard: every admin route is authorized by a check its decorator records, or is listed by name.

Scanning approach: walk the LIVE ``url_map`` (``iter_admin_routes``) rather than the source,
so a route is graded by whatever actually serves it — blueprint prefix, conditional
registration, module-local decorator spellings included. Each access decorator records the
check it enforces on the wrapper it returns (``access_checks``), so a route that loses its
decorator is reported on the next run.

``AccessClass`` is what the recorded checks of a view prove about the caller. ``_TABLE`` states
what the guard does with each class on each URL shape: the rule passes, the rule is refused,
or one list must name it. The module refuses to load unless the table has a cell for every
class on both shapes, so no rule passes because nothing names its case.

The lists hold the rules that no decorator authorizes for their URL shape:

- ``EXEMPT``: a rule that takes ``<tenant_id>`` and proves neither membership, an API key, nor a
  super admin. A row is a login entry point, or a route that should prove membership and does
  not yet (``Debt``, with the issue that fixes it).
- ``PUBLIC``: a rule without ``<tenant_id>`` whose view carries no access decorator. A ``Public``
  row says what the route serves to a caller with no session. A ``BodyCheck`` row names the
  check that the view makes in its own body.
- ``SESSION_ONLY_ROUTES``: a rule without ``<tenant_id>`` under ``require_auth()`` alone. A
  ``SessionOnly`` row says why the route names no tenant. A ``BodyCheck`` row names the tenant
  check that the view makes.
- ``GET_WRITES``: a GET-capable rule under ``require_tenant_access`` that is known to write
  stored state, with the role floor its ``GET`` runs at and the issue that removes the write
  or raises the floor. The guard derives the rules that ``log_admin_action`` audits on ``GET``,
  and it cannot see any other write.

In ``EXEMPT``, ``PUBLIC`` and ``SESSION_ONLY_ROUTES`` a new rule fails immediately, and a row
whose rule changed class, or is gone, fails as stale. ``GET_WRITES`` does the same for the rules
the guard derives. Every row also states a claim, and ``problem`` on its type checks that claim
against the route: the ``# FIXME(#n)`` above the route of a row that cites an issue, the check a
``BodyCheck`` row names, the floor of a GET write, and the call that a write read by hand goes
through. Each list may only shrink.

A ``BodyCheck`` row passes when the view makes the named check itself or through one function
defined in its module (``_checks_made``). That proves the check is made. It does not prove that
the branch refuses the caller.

A view can also take the tenant from the query string or the body
(``request.args.get("tenant_id")``), where no URL argument scopes it. The source is scanned for
those reads: each such view calls ``tenant_access_refusal`` (directly or through a helper in
its module), or sits in ``REQUEST_TENANT_EXEMPT`` with the reason it checks some other way.
That set only shrinks too.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, Protocol

import pytest
from flask import Flask, session

from scripts.admin_routes import AdminRoute, iter_admin_routes
from src.admin.auth_helpers import ApiKeyCheck, require_api_key_auth
from src.admin.utils.audit_decorator import audit_operations, log_admin_action
from src.admin.utils.helpers import (
    AccessCheck,
    SessionCheck,
    TenantAccessCheck,
    access_checks,
    attach_access_check,
    require_auth,
    require_tenant_access,
    tenant_access_refusal,
)
from src.core.database.integrity import resolve_or_write
from src.core.database.models import UserRole
from tests.helpers.admin_session import admin_test_app, scratch_route_app
from tests.unit._architecture_helpers import (
    assert_violations_match_allowlist,
    called_function_names,
    parse_module,
    repo_root,
)

pytestmark = pytest.mark.arch_guard

#: ``(endpoint, rule)``: what a row is keyed on, and what the guard reports.
Key = tuple[str, str]


class AccessClass(Enum):
    """What the access checks that a view's decorators recorded prove about the caller."""

    #: ``require_tenant_access``: the caller belongs to the tenant in the URL.
    MEMBERSHIP = "membership"
    #: ``require_api_key_auth``: a machine caller, which has no user session to scope.
    API_KEY = "api key"
    #: ``require_auth(admin_only=True)``: the tenant is the subject of the action, not the caller's scope.
    SUPER_ADMIN_ONLY = "super admin only"
    #: ``require_auth()``: a signed-in user and nothing about a tenant. That is how the four routes
    #: of #2203 leaked one tenant's revenue and catalogue to any logged-in user of another.
    SESSION_ONLY = "session only"
    #: No access decorator, or only a check of a kind this guard does not know.
    NONE = "none"


class Outcome(Enum):
    """What the guard does with a rule, decided by its URL shape and the class of its view."""

    PASSES = "passes"
    REFUSED = "is refused"
    IN_EXEMPT = "needs a row in EXEMPT"
    IN_PUBLIC = "needs a row in PUBLIC"
    IN_SESSION_ONLY_ROUTES = "needs a row in SESSION_ONLY_ROUTES"


#: The decision table: (the rule takes ``<tenant_id>``, the class of its view) -> the outcome.
_TABLE: dict[tuple[bool, AccessClass], Outcome] = {
    (True, AccessClass.MEMBERSHIP): Outcome.PASSES,
    (True, AccessClass.API_KEY): Outcome.PASSES,
    (True, AccessClass.SUPER_ADMIN_ONLY): Outcome.PASSES,
    (True, AccessClass.SESSION_ONLY): Outcome.IN_EXEMPT,
    (True, AccessClass.NONE): Outcome.IN_EXEMPT,
    # require_tenant_access reads the tenant from the URL, so without <tenant_id> every call fails.
    (False, AccessClass.MEMBERSHIP): Outcome.REFUSED,
    (False, AccessClass.API_KEY): Outcome.PASSES,
    (False, AccessClass.SUPER_ADMIN_ONLY): Outcome.PASSES,
    (False, AccessClass.SESSION_ONLY): Outcome.IN_SESSION_ONLY_ROUTES,
    (False, AccessClass.NONE): Outcome.IN_PUBLIC,
}


def _verify_table_is_total() -> None:
    """Refuse to load when a URL shape and class have no cell, or a cell names no such pair."""
    cells = {(takes_tenant, access) for takes_tenant in (True, False) for access in AccessClass}
    if set(_TABLE) != cells:
        raise AssertionError(f"_TABLE is not total: no cell for {cells - set(_TABLE)}, unknown {set(_TABLE) - cells}")


_verify_table_is_total()

#: The check of a view that tests the session by hand: ``"user" in session``, or its negation, as
#: the condition of an ``if``.
SESSION_TEST = '"user" in session'

#: The check of a view that asks about the tenant it read from the request.
TENANT_CHECK = tenant_access_refusal.__name__

#: The checks that decide access.
_DECIDING_CHECKS = frozenset({SESSION_TEST, TENANT_CHECK})


class Row(Protocol):
    """A row of one of this guard's lists: it states a claim about its route, and checks it."""

    def problem(self, route: AdminRoute) -> str | None:
        """What is wrong with the row for *route*, or None."""


class LoginEntry(NamedTuple):
    """A login entry point: the caller has no session yet, by definition, so there is nothing to scope."""

    def problem(self, route: AdminRoute) -> None:
        """A reason is all the row states: the guard reads nothing more off the route."""
        return None


class Debt(NamedTuple):
    """A route that should prove membership and does not yet. *issue* is the GitHub issue or PR that fixes it."""

    issue: int
    reason: str

    def problem(self, route: AdminRoute) -> str | None:
        return _uncited(route, self.issue)


_LOGIN_ENTRY = LoginEntry()

# (endpoint, rule) -> why nothing in its wrapper chain authorizes the caller. Only ever shrinks.
EXEMPT: dict[Key, LoginEntry | Debt] = {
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

    def problem(self, route: AdminRoute) -> None:
        """A reason is all the row states: the guard reads nothing more off the route."""
        return None


class BodyCheck(NamedTuple):
    """A route whose view decides access in its own body. *check* is ``SESSION_TEST`` or ``TENANT_CHECK``.

    The view makes the check itself, or through one function defined in its module.
    """

    check: str

    def problem(self, route: AdminRoute) -> str | None:
        counted = _DECIDING_CHECKS
        if _access_class(route.view) is AccessClass.SESSION_ONLY:
            # require_auth() has already proved the session, so under it only a tenant check adds anything.
            counted -= {SESSION_TEST}
        return None if self.check in _view_checks(route.view, counted) else _BODY_CHECK_FIX_HINT


class SessionOnly(NamedTuple):
    """A route any signed-in user may call. *reason* says why it names no tenant."""

    reason: str

    def problem(self, route: AdminRoute) -> None:
        """A reason is all the row states: the guard reads nothing more off the route."""
        return None


_PROBE = Public("health probe: a fixed body, read by a load balancer with no session")
_SCHEMA = Public("the JSON Schema service: schemas of the AdCP responses and their index, fetched by clients")
_OAUTH_CALLBACK = Public(
    "the OAuth provider sends the browser here; the flow's state is in the session that started it"
)
_SIGNUP_ENTRY = Public("self-service signup entry: the caller has no session yet")
_SESSION_DECIDES = BodyCheck(SESSION_TEST)
_TENANT_DECIDES = BodyCheck(TENANT_CHECK)

# (endpoint, rule) of every rule without <tenant_id> whose view carries no access decorator. Only ever shrinks.
PUBLIC: dict[Key, Public | BodyCheck | LoginEntry] = {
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
    ("public.signup_onboarding", "/signup/onboarding"): _SESSION_DECIDES,
    ("public.provision_tenant", "/signup/provision"): _SESSION_DECIDES,
    ("public.signup_complete", "/signup/complete"): _TENANT_DECIDES,
}

# (endpoint, rule) of every rule without <tenant_id> whose view carries require_auth() and nothing
# stronger. Only ever shrinks.
SESSION_ONLY_ROUTES: dict[Key, BodyCheck | SessionOnly] = {
    ("format_search.search_formats", "/api/formats/search"): _TENANT_DECIDES,
    ("format_search.list_all_formats", "/api/formats/list"): _TENANT_DECIDES,
    ("format_search.list_creative_agents", "/api/formats/agents"): _TENANT_DECIDES,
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
    "SESSION_TEST or TENANT_CHECK). " + _LIST_ONLY_SHRINKS
)

_SESSION_ONLY_FIX_HINT = (
    "require_auth() proves a signed-in user and nothing about a tenant. A route that acts on a tenant takes "
    "<tenant_id> in its path and @require_tenant_access(); a super-admin action takes "
    "@require_auth(admin_only=True). Add a row to SESSION_ONLY_ROUTES only for a route that names no tenant "
    "(SessionOnly, with the reason), or for one whose view checks the tenant it reads from the request "
    "(BodyCheck(TENANT_CHECK)). " + _LIST_ONLY_SHRINKS
)

_BODY_CHECK_FIX_HINT = (
    "the view no longer makes the check its BodyCheck row names, in its own body or through one function of its "
    'module. A row names SESSION_TEST (an if on "user" in session) or TENANT_CHECK (a call to '
    "tenant_access_refusal). Under require_auth() only TENANT_CHECK counts: the decorator has already proved "
    "the session. Give the route an access decorator and remove the row, or name the check the view makes."
)


class AuditedOnGet(NamedTuple):
    """A GET-capable rule that ``log_admin_action`` audits: the audit row is written when the form opens.

    The guard derives these rules (``_audited_on_get``). *floor* is the tenant role the ``GET``
    runs at, and *issue* is the GitHub issue that stops the write.
    """

    floor: UserRole
    issue: int

    def problem(self, route: AdminRoute) -> str | None:
        return _wrong_floor(route, self.floor) or _uncited(route, self.issue)


class WriteOnGet(NamedTuple):
    """A GET-capable rule whose view was read by hand and writes stored state through *call*.

    *floor* is the tenant role the ``GET`` runs at, *issue* is the GitHub issue that removes the
    write or raises the floor, and *writes* says what the view stores.
    """

    floor: UserRole
    issue: int
    writes: str
    call: Callable[..., Any]

    def problem(self, route: AdminRoute) -> str | None:
        name = self.call.__name__
        if name not in _view_checks(route.view, frozenset({name})):
            return f"the view no longer calls {name}, so the write the row describes is gone: remove the row"
        return _wrong_floor(route, self.floor) or _uncited(route, self.issue)


_AUDIT_ROW_ON_GET = AuditedOnGet(UserRole.VIEWER, 2589)

# (endpoint, rule) of every GET-capable rule under require_tenant_access that is known to write
# stored state. A GET runs at the role the route passes to require_tenant_access, and skips the
# CSRF check. Where log_admin_action sits outside require_tenant_access (#2110), it writes its
# row whatever the access check answers, so there the floor is the view's and not the write's.
# The guard derives the audited rules from the mark log_admin_action records. It cannot see any
# other write: list_property_tags was read by hand, and #2861 tracks reading the other
# GET-capable routes. When #2589 stops the decorator writing on a safe method, that change
# deletes _audited_on_get and the AuditedOnGet rows. Only ever shrinks.
GET_WRITES: dict[Key, AuditedOnGet | WriteOnGet] = {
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
    ("authorized_properties.list_property_tags", "/tenant/<tenant_id>/property-tags"): WriteOnGet(
        UserRole.VIEWER, 2746, "the all_inventory property tag, when it is missing", resolve_or_write
    ),
}

_GET_WRITE_FIX_HINT = (
    "log_admin_action writes its audit row on every method, so a view that shows a form on GET and saves it on "
    "POST records the operation when the form opens (#2589). Give the form and the save separate views. The "
    "AuditedOnGet rows are the views that predate this guard. GET_WRITES only shrinks: a row whose view is no "
    "longer audited, or no longer accepts GET, is reported as stale and must be removed."
)

#: Every list by name, for the one test that asks each row what is wrong with it.
_LISTS: dict[str, Mapping[Key, Row]] = {
    "EXEMPT": EXEMPT,
    "PUBLIC": PUBLIC,
    "SESSION_ONLY_ROUTES": SESSION_ONLY_ROUTES,
    "GET_WRITES": GET_WRITES,
}


def _access_class(view: Callable[..., Any]) -> AccessClass:
    """The class of *view*, read from the access checks its decorators recorded.

    Membership decides wherever it sits in the chain, then an API key, then super admin. A view
    whose only checks are ``require_auth()`` is session only, and a view with no check that this
    function knows has none.
    """
    checks = access_checks(view)
    kinds = {type(check) for check in checks}
    if TenantAccessCheck in kinds:
        return AccessClass.MEMBERSHIP
    if ApiKeyCheck in kinds:
        return AccessClass.API_KEY
    if SessionCheck(admin_only=True) in checks:
        return AccessClass.SUPER_ADMIN_ONLY
    return AccessClass.SESSION_ONLY if SessionCheck in kinds else AccessClass.NONE


def _routes(app: Flask) -> dict[Key, AdminRoute]:
    """Every rule of *app* under its ``(endpoint, rule)`` key.

    Each rule is graded by its own view. ``Rule.__eq__`` compares the path alone, so testing
    membership in a list of guarded rules would pass an unguarded view that shares its path
    with a guarded one.
    """
    return {(route.endpoint, route.path): route for route in iter_admin_routes(app)}


def _graded(app: Flask) -> dict[Outcome, set[Key]]:
    """The key of every rule of *app*, under the outcome ``_TABLE`` gives its URL shape and its view's class."""
    graded: dict[Outcome, set[Key]] = {outcome: set() for outcome in Outcome}
    for key, route in _routes(app).items():
        graded[_TABLE["tenant_id" in route.arguments, _access_class(route.view)]].add(key)
    return graded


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


# Ceiling: this proves that the function, or one function of its module that it calls, makes the
# check. It does not prove that the branch refuses the caller. #2736 replaces the BodyCheck rows
# with a category the view declares and one hook enforces.
def _checks_made(definition: ast.AST, module: ast.Module, counted: frozenset[str]) -> set[str]:
    """The checks of *counted* that *definition* makes, itself or through one function defined in *module*.

    A check is a call by that name, or ``SESSION_TEST`` for an ``if`` whose condition tests the
    session. This is the one meaning of "makes the check, directly or through a helper of its
    module": the rows read it for a live view, and the request-tenant scan for a parsed one.
    """
    called = called_function_names(definition)
    helpers = [
        node
        for node in ast.walk(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in called
    ]
    made: set[str] = set()
    for function in (definition, *helpers):
        made |= called_function_names(function)
        if any(
            _tests_the_session(node)
            for branch in ast.walk(function)
            if isinstance(branch, ast.If)
            for node in ast.walk(branch.test)
        ):
            made.add(SESSION_TEST)
    return made & counted


def _view_checks(view: Callable[..., Any], counted: frozenset[str]) -> set[str]:
    """The checks of *counted* that *view*'s own function makes, or none when it has no ``def`` to read."""
    definition = _definition(view)
    if definition is None:
        return set()
    return _checks_made(definition, parse_module(Path(inspect.unwrap(view).__code__.co_filename)), counted)


def _uncited(route: AdminRoute, issue: int) -> str | None:
    """What is wrong when no ``# FIXME(#issue)`` stands above the first decorator of *route*'s view.

    A row that cites an issue and the comment at its route state one fact; this is what keeps them one.
    """
    comments = inspect.getcomments(inspect.unwrap(route.view)) or ""
    return None if f"FIXME(#{issue})" in comments else f"no '# FIXME(#{issue})' above the view's first decorator"


def _wrong_floor(route: AdminRoute, floor: UserRole) -> str | None:
    """What is wrong when *route* does not serve ``GET`` at *floor*.

    A ``GET`` runs at the role the route passes to ``require_tenant_access`` (``role_permits``).
    """
    if "GET" not in route.methods:
        return "the rule does not accept GET: remove the row"
    if TenantAccessCheck(role=floor) not in access_checks(route.view):
        return f"the view does not record require_tenant_access(role={floor!r}): correct the row's floor"
    return None


def _audited_on_get(app: Flask) -> set[Key]:
    """The key of every GET-capable rule whose view ``log_admin_action`` audits.

    The decorator writes its row on every method, and only when the URL names a tenant.
    """
    return {
        key
        for key, route in _routes(app).items()
        if "GET" in route.methods and "tenant_id" in route.arguments and audit_operations(route.view)
    }


def _row_problems(app: Flask, rows: Mapping[Key, Row]) -> dict[Key, str]:
    """What is wrong with each row of *rows*, by key: its own ``problem``, or that *app* has no such rule."""
    routes = _routes(app)
    return {
        key: problem
        for key, row in rows.items()
        if (problem := row.problem(routes[key]) if key in routes else "the url_map has no such rule")
    }


@pytest.fixture(scope="module")
def app() -> Flask:
    return admin_test_app()


@pytest.fixture(scope="module")
def graded(app: Flask) -> dict[Outcome, set[Key]]:
    return _graded(app)


@dataclass(frozen=True)
class _UnknownCheck(AccessCheck):
    """An access check of a kind the classifier does not know."""

    @property
    def guard(self) -> Callable[..., Any]:
        return _records_an_unknown_check


def _records_an_unknown_check(view: Callable[..., Any]) -> Callable[..., Any]:
    """A decorator that records an ``_UnknownCheck`` on *view* and enforces nothing."""
    return attach_access_check(view, _UnknownCheck())


def test_detector_recognises_each_decorator_and_nothing_else() -> None:
    """A detector that matched every view would report zero violations — grade it first."""

    def view(tenant_id: str) -> None:
        return None

    api_key = require_api_key_auth(setting="sync_api_key", config_key="sync_api_key", header="X-API-Key")

    assert _access_class(require_tenant_access()(view)) is AccessClass.MEMBERSHIP
    assert _access_class(require_auth()(require_tenant_access()(view))) is AccessClass.MEMBERSHIP
    assert _access_class(api_key(view)) is AccessClass.API_KEY
    assert _access_class(require_auth(admin_only=True)(view)) is AccessClass.SUPER_ADMIN_ONLY
    # A logged-in user is not a member, and not a super admin either.
    assert _access_class(require_auth()(view)) is AccessClass.SESSION_ONLY
    assert _access_class(view) is AccessClass.NONE


def test_each_cell_of_the_table_sends_its_rule_to_its_outcome() -> None:
    """One rule for each URL shape and class, and where the guard puts it, stated here by hand.

    ``session`` and ``none`` on a ``<tenant_id>`` rule are the shape of #2203 and of a forgotten
    decorator. ``none`` without ``<tenant_id>`` is the shape the guard could not see before: no
    ``<tenant_id>``, no decorator, no tenant key read from the request. An ``unknown`` view
    carries only a check of a kind the classifier does not know, and a ``stacked`` view carries
    membership under another decorator.
    """
    decorate: dict[str, Callable[..., Any]] = {
        "membership": require_tenant_access(),
        "api_key": require_api_key_auth(setting="sync_api_key", config_key="sync_api_key", header="X-API-Key"),
        "super_admin": require_auth(admin_only=True),
        "session": require_auth(),
        "none": lambda view: view,
        "unknown": _records_an_unknown_check,
        "stacked": lambda view: require_auth(admin_only=True)(require_tenant_access()(view)),
    }
    app = scratch_route_app(
        *(
            (f"/tenant/<tenant_id>/{name}", f"tenant_{name}", wrap(lambda tenant_id: ""))
            for name, wrap in decorate.items()
        ),
        *((f"/{name}", name, wrap(lambda: "")) for name, wrap in decorate.items()),
    )

    def tenant(*names: str) -> set[Key]:
        return {(f"tenant_{name}", f"/tenant/<tenant_id>/{name}") for name in names}

    def plain(*names: str) -> set[Key]:
        return {(name, f"/{name}") for name in names}

    assert _graded(app) == {
        Outcome.PASSES: tenant("membership", "api_key", "super_admin", "stacked") | plain("api_key", "super_admin"),
        Outcome.REFUSED: plain("membership", "stacked"),
        Outcome.IN_EXEMPT: tenant("session", "none", "unknown"),
        Outcome.IN_PUBLIC: plain("none", "unknown"),
        Outcome.IN_SESSION_ONLY_ROUTES: plain("session"),
    }


def test_an_unguarded_view_on_a_guarded_path_is_reported() -> None:
    """Each rule is graded by its own view: a path with one guarded view can still carry an unguarded one."""
    path = "/tenant/<tenant_id>/thing"
    app = scratch_route_app(
        (path, "read", require_tenant_access()(lambda tenant_id: ""), ["GET"]),
        (path, "write", lambda tenant_id: "", ["PUT"]),
    )

    assert _graded(app)[Outcome.IN_EXEMPT] == {("write", path)}


def test_every_tenant_rule_is_authorized_or_is_exempt(app: Flask, graded: dict[Outcome, set[Key]]) -> None:
    seen = {_access_class(route.view) for route in _routes(app).values()}
    authorizing = {access for (_, access), outcome in _TABLE.items() if outcome is Outcome.PASSES}
    assert seen >= authorizing, (
        f"non-vacuity: the url_map walk found only {sorted(access.value for access in seen)}; a detector that "
        f"finds no rule of its kind is not reading the wrapper chain"
    )

    assert_violations_match_allowlist(graded[Outcome.IN_EXEMPT], set(EXEMPT), fix_hint=_FIX_HINT)


def test_a_membership_check_is_only_on_a_rule_that_names_the_tenant(graded: dict[Outcome, set[Key]]) -> None:
    """``require_tenant_access`` reads ``tenant_id`` from the URL, so on a rule without it every call fails."""
    assert graded[Outcome.REFUSED] == set()


def test_every_rule_without_a_tenant_is_authorized_or_is_listed(graded: dict[Outcome, set[Key]]) -> None:
    assert_violations_match_allowlist(graded[Outcome.IN_PUBLIC], set(PUBLIC), fix_hint=_PUBLIC_FIX_HINT)
    assert_violations_match_allowlist(
        graded[Outcome.IN_SESSION_ONLY_ROUTES], set(SESSION_ONLY_ROUTES), fix_hint=_SESSION_ONLY_FIX_HINT
    )


def test_every_row_states_what_its_route_does(app: Flask) -> None:
    """Every row of every list is asked what is wrong with it, so no kind of row goes unchecked."""
    problems = [
        f"{name}[{key}]: {problem}"
        for name, rows in _LISTS.items()
        for key, problem in sorted(_row_problems(app, rows).items())
    ]
    assert not problems, "\n".join(problems)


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


def _helper_checking_the_tenant() -> str | None:
    return "refused" if tenant_access_refusal("t") is not None else None


def _view_trusting_a_helper() -> str:
    return _helper_testing_the_session() or ""


def _view_trusting_an_empty_helper() -> str:
    return _helper_checking_nothing() or ""


def _view_asking_about_the_tenant() -> str:
    return _helper_checking_the_tenant() or ""


def test_a_body_check_row_names_a_check_the_view_makes() -> None:
    def refuses_by_call() -> str:
        if tenant_access_refusal("t") is not None:
            return "refused"
        return ""

    def refuses_by_session() -> str:
        if "user" not in session or "available_tenants" not in session:
            return "login"
        return ""

    def refuses_when_not_signed_in() -> str:
        if "user" in session:
            return ""
        return "login"

    def only_reports() -> str:
        return str("user" in session)

    def reports_inside_a_branch(verbose: bool = True) -> str:
        if verbose:
            return str("user" in session)
        return ""

    def tests_another_key() -> str:
        if "signup_flow" not in session:
            return "start"
        return ""

    def tests_another_container(form: dict[str, str]) -> str:
        if "user" not in form:
            return "missing"
        return ""

    def made(view: Callable[..., Any]) -> set[str]:
        return _view_checks(view, _DECIDING_CHECKS)

    assert made(refuses_by_call) == {TENANT_CHECK}
    assert made(refuses_by_session) == {SESSION_TEST}
    assert made(refuses_when_not_signed_in) == {SESSION_TEST}
    # Only the CONDITION of an ``if`` decides: a comparison elsewhere reports (core.admin_index logs one).
    assert made(only_reports) == set()
    assert made(reports_inside_a_branch) == set()
    # Only the key "user", looked up in the name ``session``, is the session test.
    assert made(tests_another_key) == set()
    assert made(tests_another_container) == set()
    # A view with no function of its own to read (a partial, a callable object) proves nothing.
    assert made(partial(refuses_by_session)) == set()


def test_a_body_check_row_whose_view_lost_the_check_is_reported() -> None:
    app = scratch_route_app(("/kept", "kept", _view_testing_the_session), ("/lost", "lost", _view_checking_nothing))
    rows = {("kept", "/kept"): BodyCheck(SESSION_TEST), ("lost", "/lost"): BodyCheck(SESSION_TEST)}

    assert set(_row_problems(app, rows)) == {("lost", "/lost")}


def test_a_body_check_row_is_proven_through_a_function_of_the_views_module() -> None:
    """The view may make its check through one function of its module. The guard reads that function."""
    app = scratch_route_app(
        ("/kept", "kept", _view_trusting_a_helper), ("/lost", "lost", _view_trusting_an_empty_helper)
    )
    rows = {("kept", "/kept"): BodyCheck(SESSION_TEST), ("lost", "/lost"): BodyCheck(SESSION_TEST)}

    assert set(_row_problems(app, rows)) == {("lost", "/lost")}


def test_a_session_test_proves_nothing_under_require_auth() -> None:
    """``require_auth()`` has already proved the session, so the row of a signed-in route needs a tenant check."""
    app = scratch_route_app(
        ("/session", "session", require_auth()(_view_testing_the_session)),
        ("/helper", "helper", require_auth()(_view_trusting_a_helper)),
        ("/tenant", "tenant", require_auth()(_view_asking_about_the_tenant)),
    )
    rows = {
        ("session", "/session"): BodyCheck(SESSION_TEST),
        ("helper", "/helper"): BodyCheck(TENANT_CHECK),
        ("tenant", "/tenant"): BodyCheck(TENANT_CHECK),
    }

    assert set(_row_problems(app, rows)) == {("session", "/session"), ("helper", "/helper")}


# FIXME(#1): a specimen citation, which the tests of the rows that cite an issue read.
def _view_cited_at_its_def(tenant_id: str) -> str:
    return ""


def _view_with_no_citation(tenant_id: str) -> str:
    return ""


def test_a_row_that_cites_an_issue_needs_the_fixme_at_its_route() -> None:
    """A row that cites an issue and the ``# FIXME(#n)`` above its route state one fact; this is what keeps them one."""
    cited, uncited = ("cited", "/tenant/<tenant_id>/cited"), ("uncited", "/tenant/<tenant_id>/uncited")
    app = scratch_route_app(
        (cited[1], cited[0], require_tenant_access()(_view_cited_at_its_def)),
        (uncited[1], uncited[0], require_tenant_access()(_view_with_no_citation)),
    )

    for row in (Debt(1, "a specimen"), AuditedOnGet(UserRole.VIEWER, 1)):
        assert set(_row_problems(app, {cited: row, uncited: row})) == {uncited}
    # The comment cites one issue: it does not cover a row that cites another.
    assert set(_row_problems(app, {cited: Debt(2, "a specimen")})) == {cited}


def test_a_form_view_audited_on_get_is_reported() -> None:
    audited = log_admin_action("edit_thing")
    app = scratch_route_app(
        ("/tenant/<tenant_id>/form", "form", audited(lambda tenant_id: ""), ["GET", "POST"]),
        ("/tenant/<tenant_id>/save", "save", audited(lambda tenant_id: ""), ["POST"]),
        # log_admin_action writes a row only when the URL names a tenant (core.create_tenant).
        ("/form", "operator_form", audited(lambda: ""), ["GET", "POST"]),
    )

    assert _audited_on_get(app) == {("form", "/tenant/<tenant_id>/form")}


def test_a_get_write_row_states_the_floor_its_route_runs_at() -> None:
    tags, save = ("tags", "/tenant/<tenant_id>/tags"), ("save", "/tenant/<tenant_id>/save")
    app = scratch_route_app(
        (tags[1], tags[0], require_tenant_access()(_view_cited_at_its_def)),
        (save[1], save[0], require_tenant_access()(_view_cited_at_its_def), ["POST"]),
    )

    assert _row_problems(app, {tags: AuditedOnGet(UserRole.VIEWER, 1)}) == {}
    assert set(_row_problems(app, {tags: AuditedOnGet(UserRole.ADMIN, 1)})) == {tags}
    assert set(_row_problems(app, {save: AuditedOnGet(UserRole.VIEWER, 1)})) == {save}
    assert set(_row_problems(app, {("gone", "/gone"): AuditedOnGet(UserRole.VIEWER, 1)})) == {("gone", "/gone")}


def _specimen_write() -> None:
    """Stands in for the call that a view writes through."""


# FIXME(#1): a specimen citation, as above.
def _view_that_writes(tenant_id: str) -> str:
    _specimen_write()
    return ""


def test_a_write_read_by_hand_goes_stale_when_the_view_stops_making_it() -> None:
    wrote, stopped = ("wrote", "/tenant/<tenant_id>/wrote"), ("stopped", "/tenant/<tenant_id>/stopped")
    app = scratch_route_app(
        (wrote[1], wrote[0], require_tenant_access()(_view_that_writes)),
        (stopped[1], stopped[0], require_tenant_access()(_view_cited_at_its_def)),
    )
    row = WriteOnGet(UserRole.VIEWER, 1, "a specimen", _specimen_write)

    assert set(_row_problems(app, {wrote: row, stopped: row})) == {stopped}


def test_every_get_capable_rule_known_to_write_is_listed(app: Flask) -> None:
    audited = {key for key, row in GET_WRITES.items() if isinstance(row, AuditedOnGet)}
    assert_violations_match_allowlist(_audited_on_get(app), audited, fix_hint=_GET_WRITE_FIX_HINT)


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
        for node in functions:
            if not any(".route(" in ast.unparse(d) for d in node.decorator_list):
                continue
            decorators = {ast.unparse(d).split("(", 1)[0] for d in node.decorator_list}
            if "require_tenant_access" in decorators or _checks_made(node, tree, frozenset({TENANT_CHECK})):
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
