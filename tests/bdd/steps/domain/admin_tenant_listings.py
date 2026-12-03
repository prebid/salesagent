"""BDD step definitions for BR-ADMIN-TENANT-LISTINGS: the listings of every tenant a deployment holds, and one tenant's detail.

The harness (``AdminTenantListingEnv``) is provided by the ``_harness_env`` fixture in
tests/bdd/conftest.py. The deployment and sign-in steps (``the deployment serves many
tenants``, ``the operator is signed in as ..., found a super admin just now``) come from
tests/bdd/steps/domain/admin_super_admin.py, and ``the page returns status`` from
tests/bdd/steps/domain/admin_accounts.py; all of them read the same ``ctx["admin_page"]`` key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from tests.bdd.steps.domain.admin_accounts import _assert_json_body, _require_admin_page
from tests.bdd.steps.generic._table import as_bool, comma_list, rows

if TYPE_CHECKING:
    from tests.harness.admin_tenant_listings import AdminTenantListingEnv

#: The "ad server" cells that are not an ad server's name: a tenant that names none, and one
#: whose name is empty. Both are what the index's "not-configured" filter keeps.
_NO_AD_SERVER: dict[str, str | None] = {"(none)": None, "(empty)": ""}


def _env(ctx: dict) -> AdminTenantListingEnv:
    """Get the tenant-listing harness from context."""
    return ctx["env"]


def _index_page(ctx: dict) -> BeautifulSoup:
    """The all-tenants index the last When loaded, parsed."""
    return BeautifulSoup(_require_admin_page(ctx).data, "html.parser")


# ═══════════════════════════════════════════════════════════════════════════
# GIVEN steps
# ═══════════════════════════════════════════════════════════════════════════


@given("the deployment holds the tenants:")
def given_deployment_holds_tenants(ctx: dict, datatable: list) -> None:
    """One tenant per row, holding a media buy and an adapter configuration where the row says so."""
    env = _env(ctx)
    for row in rows(datatable):
        ad_server = row["ad server"]
        env.seed_listed_tenant(
            row["name"],
            ad_server=_NO_AD_SERVER.get(ad_server, ad_server),
            holds_media_buy=as_bool(row["media buy"], field="media buy"),
            is_active=as_bool(row["active"], field="active"),
            has_adapter_config=as_bool(row["adapter config"], field="adapter config"),
            created_at=row["created"],
        )


# ═══════════════════════════════════════════════════════════════════════════
# WHEN steps
# ═══════════════════════════════════════════════════════════════════════════


@when(parsers.parse('the operator opens the admin home page with the query "{query}"'))
def when_open_admin_home_with_query(ctx: dict, query: str) -> None:
    """The index as the page itself asks for it: both filters of its form, and its paging links' page."""
    ctx["admin_page"] = _env(ctx).open_admin_home(dict(parse_qsl(query, strict_parsing=True)))


@when("the tenant management API is asked for its list of tenants")
def when_management_api_lists_tenants(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).list_management_api_tenants()


@when(parsers.parse('the tenant management API is asked for the tenant "{name}"'))
def when_management_api_gets_tenant(ctx: dict, name: str) -> None:
    ctx["admin_page"] = _env(ctx).get_listed_tenant(name)


@when("the tenant management API is asked for a tenant the deployment does not hold")
def when_management_api_gets_unknown_tenant(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).get_management_api_tenant("no-such-tenant")


# ═══════════════════════════════════════════════════════════════════════════
# THEN steps
# ═══════════════════════════════════════════════════════════════════════════


@then(parsers.parse('the index lists the tenants "{names}"'))
def then_index_lists_tenants(ctx: dict, names: str) -> None:
    """The index's rows are the tenants *names*, in that order, by the name in each row's first cell."""
    listed = [row.td.get_text(strip=True) for row in _index_page(ctx).select("table tbody tr")]
    assert listed == comma_list(names), f"Expected the index to list {comma_list(names)!r}, got {listed!r}"


@then(parsers.parse('the index says "{count_line}"'))
def then_index_counts_tenants(ctx: dict, count_line: str) -> None:
    """The index's whole count line, as the operator reads it: how many tenants it shows, of how
    many the filters keep, and which page that is when there is more than one."""
    marker = _index_page(ctx).find(string=lambda text: "Showing:" in text)
    said = " ".join(marker.parent.get_text().split()) if marker is not None else None
    assert said == count_line, f"Expected the index to say {count_line!r}, got {said!r}"


@then(parsers.parse('the tenant list is "{names}", each as stored, with whether it has an adapter configuration'))
def then_tenant_list_is(ctx: dict, names: str) -> None:
    """Exactly today's body: the seeded tenants *names*, in that order, each with its stored columns."""
    _assert_json_body(ctx, _env(ctx).expected_tenant_list_body(comma_list(names)))


@then(parsers.parse('the tenant detail is that of "{name}", as stored'))
def then_tenant_detail_is(ctx: dict, name: str) -> None:
    """Exactly today's body: every column, setting and count the env stored for the tenant *name*."""
    _assert_json_body(ctx, _env(ctx).expected_tenant_detail_body(name))


@then("the answer says the tenant was not found")
def then_tenant_not_found(ctx: dict) -> None:
    _assert_json_body(ctx, {"error": "Tenant not found"})
