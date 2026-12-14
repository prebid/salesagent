"""Provisioning setup stays in the environment; the buyer uses standard dispatch."""

from urllib.parse import urlsplit

from httpx import Response
from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import require_payload, wire_dict
from tests.bdd.steps.generic._dispatch import dispatch_request


@given(parsers.parse("a fresh installation with migrations {migration_state}"))
def fresh_installation(ctx: dict, migration_state: str) -> None:
    assert migration_state in {"applied", "unapplied"}
    if migration_state == "applied":
        ctx["env"].migrate()


@given("an existing sole tenant named acme")
def existing_tenant(ctx: dict) -> None:
    ctx["env"].seed_existing_tenant()


@when(parsers.parse("the deployment starts with SKIP_MIGRATIONS {skip_migrations}"))
def start_deployment(ctx: dict, skip_migrations: str) -> None:
    assert skip_migrations in {"set", "unset"}
    ctx["env"].start(skip_migrations=skip_migrations == "set")


@then("the healthy installation contains no tenants")
def no_implicit_tenant(ctx: dict) -> None:
    assert ctx["env"].tenant_ids() == []


@when("the operator runs the demo command and a buyer presents its printed credential")
def demo_buyer(ctx: dict) -> None:
    env = ctx["env"]
    env.run_demo()
    dispatch_request(ctx, credential=env.demo_credential())


@then("exactly the demo tenant exists and the buyer receives its empty account list")
def demo_works(ctx: dict) -> None:
    assert ctx["env"].demo_exit_code == 0, ctx["env"].demo_output
    assert ctx["env"].tenant_ids() == ["demo"]
    assert require_payload(ctx).accounts == []
    assert wire_dict(ctx)["accounts"] == []


@when("the operator runs the demo command")
def demo_existing(ctx: dict) -> None:
    ctx["env"].run_demo()


@then("every application row is unchanged and no credential is printed")
def demo_writes_nothing(ctx: dict) -> None:
    env = ctx["env"]
    assert env.demo_exit_code == 0, env.demo_output
    assert env.snapshot() == env.before_demo
    assert env.demo_token is None, env.demo_output


@when("a browser opens the installation entry points")
def browse_installation(ctx: dict) -> None:
    ctx["admin_responses"] = {path: ctx["env"].admin_page(path) for path in ("/", "/login", "/admin/")}


def _assert_browser_destination(response: Response, status: int, destination: str) -> None:
    assert response.status_code == status, response.text
    if status == 302:
        # Both the root Flask mount and its /admin alias serve these routes.
        assert urlsplit(response.headers["Location"]).path.removeprefix("/admin") == destination
    elif destination == "acme":
        assert "Acme Publisher" in response.text
        assert "acme.adcp.test" in response.text
    elif destination == "acme-login":
        assert "Acme Publisher Sales Agent Dashboard" in response.text
    else:
        assert destination == "login"
        assert "Administrator Access" in response.text


@then("the browser receives these entry point destinations:")
def browser_destinations(ctx: dict, datatable: list[list[str]]) -> None:
    assert datatable[0] == ["path", "status", "destination"]
    expected = {path: (int(status), destination) for path, status, destination in datatable[1:]}
    assert ctx["admin_responses"].keys() == expected.keys()
    for path, (status, destination) in expected.items():
        _assert_browser_destination(ctx["admin_responses"][path], status, destination)
