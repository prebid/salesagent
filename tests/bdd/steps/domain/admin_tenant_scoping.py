"""BDD step definitions for the features that drive one target tenant through ``AdminTenantScopingEnv``.

BR-ADMIN-TENANT-SCOPING (tenant-scoped admin routes, #2203, #2204), BR-ADMIN-FORM-PAGES (the
method a form page submits on, #2293) and BR-ADMIN-REPORTING-LINKS (links to reporting and
campaign pages, #2293) share the Background, the callers and the request step below.

Steps for the routes that take ``<tenant_id>`` from the URL. The harness
(``AdminTenantScopingEnv``) is provided by the ``_harness_env`` fixture in
tests/bdd/conftest.py. The generic admin steps (``the caller is not authenticated``,
``the page returns status``, ``the JSON response has "key" as "value"``) come from
tests/bdd/steps/domain/admin_accounts.py and read the same ``ctx["admin_page"]`` key.

"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from src.core.database.models import UserRole
from tests.bdd.steps.domain.admin_accounts import _assert_json_body, _require_admin_page
from tests.harness.admin_inventory_profile import rendered_form
from tests.harness.admin_tenant_scoping import (
    ACTIVE_BUY_BUDGET,
    NON_MATCHING_ROW_ROLE,
    POLICY_FORM,
    REDIRECTS,
    expected_inventory_list_body,
    expected_inventory_list_by_ids_body,
    expected_inventory_stats_body,
    expected_inventory_sync_check_body,
    expected_inventory_tree_body,
    expected_inventory_tree_children_body,
    expected_inventory_tree_search_body,
    expected_resynced_inventory_tree_body,
    expected_suggestions_body,
    expected_sync_status_body,
    expected_targeting_data_body,
    expected_unsynced_body,
    in_id_order,
    redirect_path,
)

if TYPE_CHECKING:
    from tests.harness.admin_tenant_scoping import AdminTenantScopingEnv


def _env(ctx: dict) -> AdminTenantScopingEnv:
    """Get the tenant-scoping harness from context."""
    return ctx["env"]


# ═══════════════════════════════════════════════════════════════════════════
# GIVEN steps
# ═══════════════════════════════════════════════════════════════════════════


@given("a target tenant with one catalogue product, one active media buy and an active member")
def given_target_tenant(ctx: dict) -> None:
    """Seed the tenant every scenario reads. Its member is somebody other than the caller."""
    _env(ctx).seed_target_tenant()


@given("the caller is an active member of a different tenant")
def given_caller_member_elsewhere(ctx: dict) -> None:
    """Logged in with an active User row in another tenant and no row in the target."""
    _env(ctx).login_as_member_of_other_tenant()


@given("the caller's membership in the target tenant is inactive")
def given_caller_inactive_member(ctx: dict) -> None:
    """Logged in with a User row in the target tenant that has is_active=False."""
    _env(ctx).login_with_target_membership(is_active=False, role=NON_MATCHING_ROW_ROLE)


@given("the caller is an active member of the target tenant")
def given_caller_active_member(ctx: dict) -> None:
    """Logged in with an active User row in the target tenant — never the super-admin bypass."""
    _env(ctx).login_with_target_membership(is_active=True)


@given(parsers.parse("the caller is an active member of the target tenant with the {role} role"))
def given_caller_active_member_with_role(ctx: dict, role: str) -> None:
    """The same active User row, holding the role the scenario names in place of the harness default."""
    _env(ctx).login_with_target_membership(is_active=True, role=UserRole(role))


@given(
    parsers.parse(
        'another tenant holds a product named "{name}" under the product id the target tenant\'s media buy names'
    )
)
def given_other_tenant_product(ctx: dict, name: str) -> None:
    _env(ctx).seed_product_of_other_tenant(name)


@given(parsers.parse('the target tenant holds a product under the default product id "{product_id}"'))
def given_target_holds_default_product(ctx: dict, product_id: str) -> None:
    """One more catalogue product, under the id of a product the suggestions offer."""
    _env(ctx).seed_target_product(product_id)


@given("the caller has loaded the inventory list of the target tenant")
def given_caller_loaded_inventory_list(ctx: dict) -> None:
    """One request for the default list, which the admin then keeps for that type and status."""
    response = _env(ctx).send("GET", "inventory list API")
    assert response.status_code == 200, f"the inventory list answered {response.status_code}"


@given("the caller is a super admin of a different tenant with no membership in the target tenant")
def given_caller_super_admin_elsewhere(ctx: dict) -> None:
    """Logged in as a super admin at another tenant; the target holds no User row for the caller."""
    _env(ctx).login_as_super_admin_of_other_tenant()


@given("the caller's session carries only test-credential keys naming a super admin of the target tenant")
def given_caller_test_credential_session(ctx: dict) -> None:
    """No sign-in at all: only the keys the removed test-credential login wrote."""
    _env(ctx).state_test_credential_session()


@given(
    "the caller is an active member of a different tenant, whose session also carries test-credential keys "
    "naming a super admin of the target tenant"
)
def given_caller_member_elsewhere_with_test_credential_keys(ctx: dict) -> None:
    """A real sign-in at another tenant, with the removed login's keys beside it."""
    _env(ctx).state_test_credential_session(signed_in_elsewhere=True)


@given("the target tenant holds an account, a creative agent and a signals agent")
def given_target_form_rows(ctx: dict) -> None:
    """The rows the edit forms open, beside the advertiser the Background's media buy belongs to."""
    _env(ctx).seed_form_rows()


@given("the target tenant's media buy has a creative assigned")
def given_creative_on_media_buy(ctx: dict) -> None:
    """The creative review page then lists the media buy among that creative's campaigns."""
    _env(ctx).assign_creative_to_media_buy()


@given(parsers.parse("the target tenant is on Google Ad Manager, named by its {setting}"))
def given_target_on_gam(ctx: dict, setting: str) -> None:
    """The tenant's ``ad server`` column, or its ``adapter config`` alone, names Google Ad Manager."""
    _env(ctx).put_target_on_gam(named_by=setting)


@given("the target tenant holds synced GAM inventory and sync jobs, and another tenant synced after it")
def given_target_holds_synced_inventory(ctx: dict) -> None:
    """``SYNCED_INVENTORY`` and ``SYNC_JOBS`` in the target tenant, and a later item and job in another tenant."""
    _env(ctx).seed_synced_inventory()


@given("the target tenant holds a placement under the GAM id of its Homepage ad unit")
def given_target_holds_placement_under_homepage_id(ctx: dict) -> None:
    """``HOMEPAGE_ID_PLACEMENT``: a second inventory type under the id a search reads Homepage by."""
    _env(ctx).seed_placement_under_homepage_id()


@given("the caller has loaded the inventory tree of the target tenant")
def given_caller_loaded_inventory_tree(ctx: dict) -> None:
    """One request for the tree, which builds it; the admin keeps a built tree for five minutes."""
    response = _env(ctx).send("GET", "inventory tree API")
    assert response.status_code == 200, f"the inventory tree answered {response.status_code}"


@given(
    "an inventory sync has since completed, bringing a new root ad unit into the target tenant, and a later one is still running"
)
def given_resync_completed_since(ctx: dict) -> None:
    """``RESYNCED_ROOT`` in the target tenant, and the completed inventory sync job that brought it in."""
    _env(ctx).seed_completed_resync()


# ═══════════════════════════════════════════════════════════════════════════
# WHEN steps
# ═══════════════════════════════════════════════════════════════════════════


@when(parsers.parse("the caller sends {method} to the {route} of the target tenant"))
def when_caller_sends(ctx: dict, method: str, route: str) -> None:
    """Send one request to one of the routes in ``ROUTES``, for the target tenant's id."""
    ctx["admin_page"] = _env(ctx).send(method, route)


@when(parsers.parse('the caller sends {method} to the {route} of the target tenant with the query "{query}"'))
def when_caller_sends_with_query(ctx: dict, method: str, route: str, query: str) -> None:
    """The same request with a query string, written as the page's script sends it."""
    ctx["admin_page"] = _env(ctx).send(method, route, query=query)


@when(parsers.parse("the caller sends {method} to the {route} of the target tenant, asking for JSON"))
def when_caller_sends_asking_for_json(ctx: dict, method: str, route: str) -> None:
    """The same request from a caller that asks for a JSON answer, so a refusal states its reason."""
    ctx["admin_page"] = _env(ctx).send(method, route, asks_for_json=True)


@when("the caller sends HEAD to the create tenant page, carrying the filled-in form")
def when_caller_sends_head_with_create_tenant_form(ctx: dict) -> None:
    """The deployment's create tenant page: it names no tenant, and only a super admin reaches it."""
    ctx["admin_page"] = _env(ctx).send_head_with_create_tenant_form()


# ═══════════════════════════════════════════════════════════════════════════
# THEN steps
# ═══════════════════════════════════════════════════════════════════════════


@then(parsers.parse("the page redirects to the {page} of the target tenant"))
def then_redirect_to_tenant_page(ctx: dict, page: str) -> None:
    """A 302 to the named page of the target tenant, by the ``REDIRECTS`` table beside the routes."""
    response = _require_admin_page(ctx)
    assert response.status_code == 302, f"Expected 302, got {response.status_code}"
    path = redirect_path(response)
    expected = REDIRECTS[page].format(tenant_id=_env(ctx).target.tenant_id)
    assert path == expected, f"Expected redirect to {expected}, got {path}"


@then("the target tenant's stored data is unchanged")
def then_target_unchanged(ctx: dict) -> None:
    """A request that must write nothing leaves the tenant's stored data as the request found it.

    The env says what that data is (``target_state``): here the tenant's row counts and every
    column of the rows its forms write; for the publisher routes (``PublisherAuthorizationEnv``) every column
    of its publisher rows and of what was derived from them.
    """
    env = _env(ctx)
    before, after = env.state_before_request, env.target_state()
    assert after == before, f"The request changed the target tenant: {before!r} became {after!r}"


@then(parsers.parse('the media buys page lists the target tenant\'s media buy with no product named "{name}"'))
def then_media_buys_page_omits_product(ctx: dict, name: str) -> None:
    """The buy's row is on the page (the page shows its id's first 12 characters), and *name* is nowhere on it."""
    html = _require_admin_page(ctx).data.decode()
    assert f"{_env(ctx).target.media_buy_id[:12]}..." in html, "the page does not list the target tenant's media buy"
    assert name not in html, f"the page names {name!r}, a product the target tenant does not hold"


@then("the revenue chart lists the target tenant's active media buy")
def then_revenue_chart_lists_buy(ctx: dict) -> None:
    """Exactly today's body: one label per principal, the buy's budget as its value."""
    _assert_json_body(ctx, {"labels": [_env(ctx).target.principal_name], "values": [float(ACTIVE_BUY_BUDGET)]})


@then("the product list is the target tenant's catalogue")
def then_product_list_is_catalogue(ctx: dict) -> None:
    """Exactly today's body: the seeded product, serialized as the handler does."""
    _assert_json_body(ctx, {"products": _env(ctx).target.products_payload})


@then("the suggestions list the default catalogue")
def then_suggestions_are_defaults(ctx: dict) -> None:
    """Exactly today's body: every default product, in the handler's order, with its metadata,
    and none marked as already created."""
    _assert_json_body(ctx, expected_suggestions_body())


@then(parsers.parse('the suggestions list the default catalogue with only "{product_id}" marked as already created'))
def then_suggestions_mark_existing(ctx: dict, product_id: str) -> None:
    """Exactly today's body, with *product_id* marked as already created and each other default product not."""
    _assert_json_body(ctx, expected_suggestions_body(frozenset({product_id})))


@then("the inventory sync check counts every item of the target tenant and reports its latest sync")
def then_inventory_sync_check_reports_latest_sync(ctx: dict) -> None:
    """Exactly today's body: every item of every type and status, and the latest sync, not the newest item's creation."""
    _assert_json_body(ctx, expected_inventory_sync_check_body())


@then(
    "the sync status counts each inventory type of the target tenant in every status, "
    "with the type's latest sync and the tenant's newest inventory sync job"
)
def then_sync_status_counts_every_status(ctx: dict) -> None:
    """Exactly today's body, per type, with the failed inventory sync as the newest job on every type."""
    _assert_json_body(ctx, expected_sync_status_body(_env(ctx).target.tenant_id))


@then("the targeting data lists the target tenant's keys, audience segments and labels, with its latest sync")
def then_targeting_data_lists_target_tenant(ctx: dict) -> None:
    """Exactly today's body, its three lists compared in ``id`` order, which the route does not fix."""
    _assert_json_body(ctx, expected_targeting_data_body(), ordered=in_id_order)


@then(
    "the inventory tree lists the target tenant's active root ad units, counts its active items "
    "and reports its latest sync"
)
def then_inventory_tree_counts_active_items(ctx: dict) -> None:
    """Exactly today's body: the one ACTIVE root ad unit, ACTIVE counts per type, and the latest sync."""
    _assert_json_body(ctx, expected_inventory_tree_body())


@then("the inventory tree lists Top Banner, the target tenant's one active ad unit under Homepage")
def then_inventory_tree_lists_children(ctx: dict) -> None:
    """Exactly today's body: the one ACTIVE child of the target tenant's Homepage, and no other tenant's ad unit."""
    _assert_json_body(ctx, expected_inventory_tree_children_body())


@then("the inventory tree nests Top Banner, the target tenant's one match, under the target tenant's Homepage")
def then_inventory_tree_nests_search_match(ctx: dict) -> None:
    """Exactly today's body: the one match under its ancestor, both the target tenant's, with the counts of the two."""
    _assert_json_body(ctx, expected_inventory_tree_search_body())


def _named_ids(inventory_ids: str) -> list[str]:
    """The GAM ids a scenario lists, comma-separated, in the order it lists them."""
    return [inventory_id.strip() for inventory_id in inventory_ids.split(",")]


@then(parsers.parse('the inventory list holds the target tenant\'s items "{inventory_ids}", in that order'))
def then_inventory_list_holds(ctx: dict, inventory_ids: str) -> None:
    """Exactly today's body: those items of the target tenant, in that order, their count, and a list not cut."""
    _assert_json_body(ctx, expected_inventory_list_body(_named_ids(inventory_ids)))


@then(
    parsers.parse(
        'the inventory list names the target tenant\'s items "{inventory_ids}", in that order, with their total'
    )
)
def then_inventory_list_names_by_id(ctx: dict, inventory_ids: str) -> None:
    """Exactly today's body for a request by id: those items of the target tenant, in that order, and their total."""
    _assert_json_body(ctx, expected_inventory_list_by_ids_body(_named_ids(inventory_ids)))


@then("the inventory tree lists the new root ad unit too, with the counts and the latest sync that sync left")
def then_inventory_tree_shows_the_resync(ctx: dict) -> None:
    """Exactly today's body over the inventory the tenant holds now: a tree built before the sync lacks the unit."""
    _assert_json_body(ctx, expected_resynced_inventory_tree_body())


@then("the inventory stats count the target tenant's items of each type in each status")
def then_inventory_stats_count_each_status(ctx: dict) -> None:
    """Exactly today's body: per type, the count in every status, STALE included, and no other tenant's item."""
    _assert_json_body(ctx, expected_inventory_stats_body(_env(ctx).target.tenant_id))


@then(parsers.parse("the {route} reports that the target tenant has synced no inventory"))
def then_route_reports_no_inventory(ctx: dict, route: str) -> None:
    """Exactly today's body for a tenant that holds no synced inventory and has run no sync."""
    _assert_json_body(ctx, expected_unsynced_body(route, _env(ctx).target.tenant_id))


@then("the reloaded policy page of the target tenant shows the posted policy form")
def then_reloaded_policy_page_shows_posted_form(ctx: dict) -> None:
    """Loaded again, the Policy page's form submits exactly what was posted: the saved policy is the one shown.

    Graded through the page, not the database: the defect of #2692 was on the read side,
    where the page rendered its defaults over whatever the save had stored.
    """
    shown = rendered_form(_env(ctx).load_page("policy page"))
    expected = {name: [value] for name, value in POLICY_FORM.items()}
    assert shown == expected, f"Expected the form {expected!r}, got {shown!r}"


@then("the policy page says the tenant has saved no policy, with policy checks off")
def then_policy_page_has_no_saved_policy(ctx: dict) -> None:
    """The "no policy saved" notice is on the page, and its form starts with both checks unticked."""
    page = _require_admin_page(ctx)
    notice = BeautifulSoup(page.data, "html.parser").find(id="no-policy-saved")
    assert notice is not None, "the page does not say that no policy is saved"
    form = rendered_form(page)
    assert (form.get("enabled"), form.get("require_manual_review")) == (None, None), (
        f"Expected both checks off, got enabled={form.get('enabled')!r}, "
        f"require_manual_review={form.get('require_manual_review')!r}"
    )


@then("the deployment holds no tenant the form names")
def then_form_created_no_tenant(ctx: dict) -> None:
    """Read from the database: a HEAD request that ran the form's POST handler would have stored the tenant."""
    assert not _env(ctx).create_tenant_form_stored_a_tenant(), "the HEAD request created the tenant its form names"


def _links_to(ctx: dict, page: str) -> bool:
    """Whether the page the When loaded has a link whose path is the named page of the target tenant."""
    links = BeautifulSoup(_require_admin_page(ctx).data, "html.parser").find_all("a", href=True)
    return _env(ctx).path_of(page) in {urlsplit(link["href"]).path for link in links}


@then(parsers.parse("the page links to the {page} of the target tenant"))
def then_page_links_to(ctx: dict, page: str) -> None:
    assert _links_to(ctx, page), f"the page has no link to the {page} of the target tenant"


@then(parsers.parse("the page has no link to the {page} of the target tenant"))
def then_page_has_no_link_to(ctx: dict, page: str) -> None:
    assert not _links_to(ctx, page), f"the page links to the {page} of the target tenant"


@then(parsers.parse("the {page} of the target tenant answers the caller with status {code:d}"))
def then_linked_page_answers(ctx: dict, page: str, code: int) -> None:
    """The page a link opens, loaded by the same caller: the link and the page agree."""
    response = _env(ctx).load_page(page)
    assert response.status_code == code, f"Expected the {page} to answer {code}, got {response.status_code}"
