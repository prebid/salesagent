"""BDD step definitions for BR-ADMIN-ACCOUNTS: Admin Account Management.

Steps for testing the admin accounts blueprint via Flask test client.
The harness (AdminAccountEnv) is provided by the _harness_env fixture
in tests/bdd/conftest.py.

"""

from __future__ import annotations

import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import TYPE_CHECKING

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import _require

if TYPE_CHECKING:
    from tests.harness.admin_accounts import AdminAccountEnv


def _env(ctx: dict) -> AdminAccountEnv:
    """Get the admin harness from context."""
    return ctx["env"]


def _datatable_to_form(datatable: list) -> dict[str, str]:
    """Convert field/value data table to form dict.

    Expects: | field | value | header row, then one row per field.
    """
    headers = [str(h) for h in datatable[0]]
    field_idx = headers.index("field")
    value_idx = headers.index("value")
    return {str(row[field_idx]).strip(): str(row[value_idx]).strip() for row in datatable[1:]}


def _find_account_id_in_ctx(ctx: dict) -> str | None:
    """Find an account_id stored in context by a previous step."""
    for key, val in ctx.items():
        if key.startswith("account_id:"):
            return val
    return None


# ═══════════════════════════════════════════════════════════════════════════
# GIVEN steps
# ═══════════════════════════════════════════════════════════════════════════


def _require_admin_page(ctx: dict) -> object:
    """The Flask response for the admin page the last When requested.

    Its OWN key, not the BDD ``ctx["response"]`` these steps used to share.
    These are admin HTML pages: there is no AdCP wire and no dispatch, so there
    is nothing to migrate them to — sharing the key only made a Flask response
    indistinguishable from a protocol payload to anything that read it.
    """
    return _require(ctx, "admin_page", hint="The admin page request may have errored instead.")


def _answer_text(ctx: dict) -> str:
    """The body of the last admin answer as the operator reads it, with HTML entities decoded."""
    return unescape(_require_admin_page(ctx).data.decode())


def _json_error(ctx: dict) -> object:
    """The ``error`` of the last admin answer's JSON body."""
    return _require_admin_page(ctx).get_json().get("error")


@given(
    parsers.parse('the tenant used "{legacy}" and now has a "{selected}" connection with a named measurement provider')
)
def given_selected_provider_connection(ctx: dict, legacy: str, selected: str) -> None:
    _env(ctx).seed_measurement_provider(legacy, selected)


@then(parsers.parse("the tenant has {count:d} named measurement providers"))
def then_saved_provider_count(ctx: dict, count: int) -> None:
    assert _env(ctx).saved_measurement_providers() == ["Independent meter"] * count


@given(parsers.parse('the seller with the "{key}" connection has its approval requirement switched off'))
def given_seller_review_connection(ctx: dict, key: str) -> None:
    _env(ctx).seed_gam_review_connection(key)


@when("the operator changes the order name template by JSON without a review setting")
def when_save_only_naming(ctx: dict) -> None:
    env = _env(ctx)
    ctx["admin_page"] = env.client.request(
        "post", f"/tenant/{env.tenant_id}/settings/business-rules", json={"order_name_template": "{campaign_name}"}
    )


@then("the tenant and GAM connection both require review")
def then_review_required(ctx: dict) -> None:
    assert _env(ctx).saved_review_settings("gam_manual_approval_required") == (True, True)


@then("the tenant and GAM connection both allow automatic approval")
def then_review_disabled(ctx: dict) -> None:
    assert _env(ctx).saved_review_settings("gam_manual_approval_required") == (False, False)


@when("the operator saves the delivery simulation settings")
def when_save_simulation_settings(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).post_adapter_config(
        {"adapter_type": "mock", "config": {"delivery_simulation": {"profile": "steady"}}}
    )


@then("the tenant and Mock connection both require review")
def then_mock_review_required(ctx: dict) -> None:
    assert _env(ctx).saved_review_settings("mock_manual_approval_required") == (True, True)


@then("the saved connection uses the requested delivery profile")
def then_saved_delivery_settings(ctx: dict) -> None:
    assert _env(ctx).saved_simulation_settings() == {"profile": "steady"}


@given("this tenant has a configured Broadstreet connection despite its legacy GAM choice")
def given_broadstreet_product_connection(ctx: dict) -> None:
    ctx["broadstreet_property_selection"] = _env(ctx).configure_broadstreet_product_authoring()


@given(parsers.parse('this tenant already has the Broadstreet editor product "{product_id}"'))
def given_broadstreet_editor_product(ctx: dict, product_id: str) -> None:
    from tests.factories.product import PRODUCT_LOCAL_MREC

    env = _env(ctx)
    env.seed_product(
        product_id,
        tenant_id=env.tenant_id,
        format_ids=None,
        format_options=[PRODUCT_LOCAL_MREC],
        implementation_config={"targeted_zone_ids": ["zone-41"]},
    )


@when(parsers.parse('the operator opens the "{operation}" product editor for "{product_id}"'))
def when_open_broadstreet_product_editor(ctx: dict, operation: str, product_id: str) -> None:
    env = _env(ctx)
    suffix = "add" if operation == "add" else f"{product_id}/edit"
    ctx["admin_page"] = env.client.request("get", env.products_path(suffix))


@then("the product form offers Broadstreet zones and pacing instead of GAM inventory")
def then_broadstreet_product_editor(ctx: dict) -> None:
    from bs4 import BeautifulSoup

    page = _require_admin_page(ctx)
    assert page.status_code == 200
    form = BeautifulSoup(page.data, "html.parser")
    assert form.select_one('.adapter-product-config[data-adapter-type="broadstreet"]') is not None
    assert form.select_one('[name="impl_targeted_zone_ids"]') is not None
    pacing = form.select_one('[name="impl_delivery_rate"]')
    assert pacing is not None
    assert {option["value"] for option in pacing.select("option")} == {"EVEN", "FRONTLOADED", "ASAP"}
    assert form.select_one('[name="targeted_ad_unit_ids"]') is None
    assert form.select_one('[name="format_options"]') is not None


@when(parsers.parse('the operator creates Broadstreet product "{product_id}" named "{name}" at a flat rate'))
def when_create_broadstreet_product(ctx: dict, product_id: str, name: str) -> None:
    from tests.factories.product import PRODUCT_LOCAL_MREC
    from tests.helpers.admin_product_form import minimal_product_create_form

    form = minimal_product_create_form(
        ctx["broadstreet_property_selection"],
        product_id=product_id,
        name=name,
        format_options=json.dumps([PRODUCT_LOCAL_MREC]),
        pricing_model_0="flat_rate",
        rate_0="450.00",
        targeted_ad_unit_ids="not-gam-inventory",
    )
    ctx["admin_page"] = _env(ctx).submit_create_product(form)


@then(parsers.parse('Broadstreet product "{product_id}" is stored as "{name}" with its image and flat rate'))
def then_broadstreet_product_created(ctx: dict, product_id: str, name: str) -> None:
    from decimal import Decimal

    from tests.factories.product import PRODUCT_LOCAL_MREC

    assert _require_admin_page(ctx).status_code == 200
    state = _env(ctx).product_authoring_state(product_id)
    assert state["product_id"] == product_id
    assert state["name"] == name
    assert state["format_options"] == [PRODUCT_LOCAL_MREC]
    assert state["pricing"] == [("flat_rate", "USD", Decimal("450.00"), True)]
    assert state["inventory_mappings"] == []
    assert "not-gam-inventory" not in state["implementation_config"].get("targeted_ad_unit_ids", [])
    ctx["broadstreet_created_state"] = state


@when(parsers.parse('the operator renames Broadstreet product "{product_id}" to "{name}" through its edit form'))
def when_edit_broadstreet_product(ctx: dict, product_id: str, name: str) -> None:
    from tests.helpers.admin_product_form import minimal_product_edit_form

    env = _env(ctx)
    form = minimal_product_edit_form(
        name=name, pricing_model_0="flat_rate", rate_0="450.00", targeted_ad_unit_ids="still-not-gam-inventory"
    )
    ctx["admin_page"] = env.submit_product_edit(env.tenant_id, product_id, form)


@then(parsers.parse('Broadstreet product "{product_id}" keeps its saved configuration and flat rate under "{name}"'))
def then_broadstreet_product_edited(ctx: dict, product_id: str, name: str) -> None:
    assert _require_admin_page(ctx).status_code == 200
    expected = ctx["broadstreet_created_state"] | {"name": name}
    assert _env(ctx).product_authoring_state(product_id) == expected


@given(parsers.parse('an admin user is authenticated for tenant "{tenant_id}"'))
def given_admin_authenticated(ctx: dict, tenant_id: str) -> None:
    """Authenticate the admin user for the given tenant.

    Overrides the harness default tenant to match the Gherkin scenario.
    """
    env = _env(ctx)
    # Use the harness's actual tenant (already created in DB)
    env.authenticate(env.tenant_id)


@given(parsers.parse('the tenant "{tenant_id}" exists in the database'))
def given_tenant_exists(ctx: dict, tenant_id: str) -> None:
    """Ensure the specified tenant exists in the database."""
    env = _env(ctx)
    env._ensure_tenant_for_id(tenant_id)


@given("the tenant has the following accounts:")
def given_tenant_has_accounts(ctx: dict, datatable: list) -> None:
    """Create accounts from a data table."""
    env = _env(ctx)
    headers = datatable[0]
    for row in datatable[1:]:
        data = dict(zip(headers, row, strict=True))
        env.create_account(
            name=data["name"],
            status=data.get("status", "active"),
            brand_domain=data.get("brand_domain"),
        )


@given(parsers.parse('the tenant has an account "{name}" with status "{status}"'))
def given_tenant_has_account(ctx: dict, name: str, status: str) -> None:
    """Create a single account with the given name and status."""
    env = _env(ctx)
    account_id = env.create_account(name=name, status=status, brand_domain=f"{name.lower().replace(' ', '-')}.com")
    ctx[f"account_id:{name}"] = account_id


@given(parsers.parse('the tenant has an account "{name}" with brand domain "{domain}" and operator "{operator}"'))
def given_tenant_has_keyed_account(ctx: dict, name: str, domain: str, operator: str) -> None:
    """Seed one account holding a specific natural key (brand domain + operator)."""
    env = _env(ctx)
    account_id = env.create_account(name=name, status="active", brand_domain=domain, operator=operator)
    ctx[f"account_id:{name}"] = account_id


@given("the admin user is not authenticated")
@given("the caller is not authenticated")
def given_admin_not_authenticated(ctx: dict) -> None:
    """Clear any existing authentication."""
    env = _env(ctx)
    env.clear_auth()


# ═══════════════════════════════════════════════════════════════════════════
# WHEN steps
# ═══════════════════════════════════════════════════════════════════════════


@when("the admin navigates to the accounts list page")
def when_navigate_list(ctx: dict) -> None:
    """GET the accounts list page."""
    env = _env(ctx)
    ctx["admin_page"] = env.get_list_page()


@when(parsers.parse('the admin navigates to the accounts list page with status filter "{status}"'))
def when_navigate_list_filtered(ctx: dict, status: str) -> None:
    """GET the accounts list page with a status filter."""
    env = _env(ctx)
    ctx["admin_page"] = env.get_list_page(status_filter=status)


@when("the admin navigates to the create account page")
def when_navigate_create(ctx: dict) -> None:
    """GET the create account form."""
    env = _env(ctx)
    ctx["admin_page"] = env.get_create_page()


@when("the admin submits the create account form with:")
def when_submit_create_form(ctx: dict, datatable: list) -> None:
    """POST the create account form with data table values.

    Data table has field/value columns (one row per field).
    """
    env = _env(ctx)
    form_data = _datatable_to_form(datatable)
    ctx["admin_page"] = env.post_create(form_data)


@when(parsers.parse('the admin navigates to the account detail page for "{name}"'))
def when_navigate_detail(ctx: dict, name: str) -> None:
    """GET the account detail page."""
    env = _env(ctx)
    account_id = ctx.get(f"account_id:{name}") or env.get_account_id_by_name(name)
    assert account_id, f"No account found with name '{name}'"
    ctx["admin_page"] = env.get_detail_page(account_id)


@when(parsers.parse('the admin navigates to the edit page for "{name}"'))
def when_navigate_edit(ctx: dict, name: str) -> None:
    """GET the account edit form."""
    env = _env(ctx)
    account_id = ctx.get(f"account_id:{name}") or env.get_account_id_by_name(name)
    assert account_id, f"No account found with name '{name}'"
    ctx["admin_page"] = env.get_edit_page(account_id)


@when("the admin submits the edit form with:")
def when_submit_edit_form(ctx: dict, datatable: list) -> None:
    """POST the edit form with data table values."""
    env = _env(ctx)
    form_data = _datatable_to_form(datatable)

    # Get account_id from a previous Given/When step
    account_id = _find_account_id_in_ctx(ctx)
    assert account_id, "No account_id in context — navigate to detail/edit first"
    ctx["admin_page"] = env.post_edit(account_id, form_data)


@when(parsers.parse('the admin sends a status change request for "{name}" to "{new_status}"'))
def when_status_change(ctx: dict, name: str, new_status: str) -> None:
    """POST a JSON status change request."""
    env = _env(ctx)
    account_id = ctx.get(f"account_id:{name}") or env.get_account_id_by_name(name)
    assert account_id, f"No account found with name '{name}'"
    ctx["admin_page"] = env.post_status_change(account_id, new_status)


# ═══════════════════════════════════════════════════════════════════════════
# THEN steps
# ═══════════════════════════════════════════════════════════════════════════


@then(parsers.parse("the page returns status {status_code:d}"))
def then_page_status(ctx: dict, status_code: int) -> None:
    """Assert HTTP status code."""
    response = _require_admin_page(ctx)
    assert response.status_code == status_code, f"Expected status {status_code}, got {response.status_code}"


@then(parsers.parse('the page contains "{text}"'))
def then_page_contains(ctx: dict, text: str) -> None:
    """Assert page HTML contains the given text."""
    html = _require_admin_page(ctx).data.decode()
    assert text in html, f"Page does not contain '{text}'"


#: What only that form's page holds, by the name a scenario gives the form.
_FORM_MARKERS = {
    "create account": 'name="brand_domain"',
    "create tenant": 'name="virtual_host"',
    "add product": "Add New Product",
    "edit product": "<h2>Edit Product</h2>",
    "add creative agent": "<h2>Add Creative Agent</h2>",
}


@then(parsers.parse("the page is the {form} form"))
def then_page_is_form(ctx: dict, form: str) -> None:
    marker = _FORM_MARKERS[form]
    assert marker in _answer_text(ctx), f"The page lacks {marker!r}, so it is not the {form} form"


@then(parsers.parse("the page shows {count:d} accounts"))
def then_page_shows_n_accounts(ctx: dict, count: int) -> None:
    """Assert the number of account rows shown on the list page."""
    html = _require_admin_page(ctx).data.decode()
    # Count table rows in the tbody (each account is a <tr> in the accounts table)
    row_count = html.count("<tr onclick=")
    assert row_count == count, f"Expected {count} accounts, found {row_count}"


@then(parsers.parse('the page shows account "{name}" with status "{status}"'))
def then_page_shows_account(ctx: dict, name: str, status: str) -> None:
    """Assert the page shows an account with the given name and status badge in the same row."""
    html = _require_admin_page(ctx).data.decode()
    assert name in html, f"Account '{name}' not found on page"
    # Find the table row containing this account name and verify the status badge
    # is within that same row (not just anywhere on the page)
    badge_class = f"status-{status}"
    rows = html.split("<tr onclick=")
    matched_row = None
    for row in rows:
        if name in row:
            matched_row = row
            break
    assert matched_row is not None, f"No table row found containing account '{name}'"
    assert badge_class in matched_row, f"Account '{name}' row does not contain status badge '{badge_class}'"


@then(parsers.parse('the page does not show account "{name}"'))
def then_page_does_not_show_account(ctx: dict, name: str) -> None:
    """Assert the page does NOT show the named account."""
    html = _require_admin_page(ctx).data.decode()
    assert name not in html, f"Account '{name}' should not be on page but was found"


@then(parsers.parse('the page shows the account status as "{status}"'))
def then_page_shows_status(ctx: dict, status: str) -> None:
    """Assert the detail page shows the expected status badge."""
    html = _require_admin_page(ctx).data.decode()
    badge_class = f"status-{status}"
    assert badge_class in html, f"Status badge '{badge_class}' not found"


class _StatusButtons(HTMLParser):
    """The page's status action buttons: each element whose ``onclick`` calls ``changeStatus``.

    Read as a browser reads them: the parser decodes the attribute's character references,
    and the call's argument is the JavaScript string literal the template wrote, so how
    the template quotes or escapes it does not matter.
    """

    _CALL = re.compile(r"\s*changeStatus\((.*)\)\s*;?\s*\Z", re.DOTALL)

    def __init__(self, html: str) -> None:
        super().__init__()
        #: Each button's label, as shown, and the status it posts.
        self.posts: dict[str, str] = {}
        self._open: tuple[str, str] | None = None  # (tag, status) of the button being read
        self._label: list[str] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if (call := self._CALL.match(dict(attrs).get("onclick") or "")) is not None:
            self._open, self._label = (tag, json.loads(call.group(1))), []

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._label.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._open is not None and tag == self._open[0]:
            self.posts[" ".join("".join(self._label).split())] = self._open[1]
            self._open = None


def _status_buttons(ctx: dict) -> dict[str, str]:
    """The last page's status action buttons, label to the status each posts."""
    return _StatusButtons(_require_admin_page(ctx).data.decode()).posts


def _status_labelled(label: str) -> str:
    """The account status a button labelled *label* stands for: ``Pending Approval`` is ``pending_approval``."""
    return label.lower().replace(" ", "_")


@then(parsers.parse('the page shows action buttons for "{buttons_str}"'))
def then_page_shows_action_buttons(ctx: dict, buttons_str: str) -> None:
    """Each named button is on the page, and posts the status its label names."""
    labels = [b.strip().strip('"') for b in buttons_str.split(" and ")]
    shown = _status_buttons(ctx)
    assert {label: shown.get(label) for label in labels} == {label: _status_labelled(label) for label in labels}, (
        f"The page's status buttons are {shown}"
    )


@then(parsers.parse('the page does not show action button for "{button_text}"'))
def then_page_no_action_button(ctx: dict, button_text: str) -> None:
    """No button carries the label, and none posts the status it names."""
    shown = _status_buttons(ctx)
    assert button_text not in shown, f"The page shows a {button_text!r} button: {shown}"
    assert _status_labelled(button_text) not in shown.values(), f"A button posts {button_text!r}: {shown}"


@then("the page does not show any status action buttons")
def then_page_no_action_buttons(ctx: dict) -> None:
    """No element on the page calls ``changeStatus`` (terminal state); the script that defines it does not count."""
    shown = _status_buttons(ctx)
    assert shown == {}, f"Found action buttons on a terminal-state account: {shown}"


@then("the admin is redirected to the accounts list")
def then_redirected_to_list(ctx: dict) -> None:
    """Assert redirect to accounts list page."""
    response = _require_admin_page(ctx)
    assert response.status_code in (302, 303), f"Expected redirect, got {response.status_code}"
    location = response.headers.get("Location", "")
    assert "/accounts/" in location or location.endswith("/accounts"), (
        f"Expected redirect to accounts list, got: {location}"
    )


@then("the admin is redirected to the account detail page")
def then_redirected_to_detail(ctx: dict) -> None:
    """Assert redirect to account detail page."""
    response = _require_admin_page(ctx)
    assert response.status_code in (302, 303), f"Expected redirect, got {response.status_code}"
    location = response.headers.get("Location", "")
    assert "/accounts/" in location, f"Expected redirect to account page, got: {location}"


@then("the admin is redirected back to the create page")
def then_redirected_to_create(ctx: dict) -> None:
    """Assert redirect back to create page (validation failure)."""
    response = _require_admin_page(ctx)
    assert response.status_code in (302, 303), f"Expected redirect, got {response.status_code}"
    location = response.headers.get("Location", "")
    assert "create" in location, f"Expected redirect to create page, got: {location}"


@then("the page returns a redirect to the login page")
def then_redirect_to_login(ctx: dict) -> None:
    """Assert unauthenticated users are redirected to the login page."""
    response = _require_admin_page(ctx)
    assert response.status_code in (302, 303), f"Expected redirect to login, got {response.status_code}"
    location = response.headers.get("Location", "")
    assert "login" in location, f"Expected redirect Location to contain 'login', got: {location}"


@then(parsers.parse('the database contains an account named "{name}"'))
def then_db_has_account(ctx: dict, name: str) -> None:
    """Assert an account with the given name exists in DB."""
    env = _env(ctx)
    account = env.get_account_from_db(name=name)
    assert account is not None, f"Account '{name}' not found in database"


@then(parsers.parse('the database does not contain an account with brand domain "{domain}"'))
def then_db_no_account_with_domain(ctx: dict, domain: str) -> None:
    """Assert no account with the given brand domain exists."""
    matches = _env(ctx).accounts_with_brand_domain(domain)

    assert matches == [], (
        f"Found {len(matches)} account(s) with brand domain '{domain}' "
        f"({[a.account_id for a in matches]}) — should not exist"
    )


@then(parsers.parse('exactly {count:d} account matches brand domain "{domain}" and operator "{operator}"'))
def then_natural_key_holds_n_accounts(ctx: dict, count: int, domain: str, operator: str) -> None:
    """Assert how many accounts the natural key resolves to.

    Counted through ``AccountRepository`` — the same query production uses to
    detect ambiguity — so the assertion grades what a buyer's ``sync_accounts``
    entry would see, not a hand-rolled equivalent that could drift from it.
    """
    env = _env(ctx)
    matches = env.accounts_on_natural_key(domain=domain, operator=operator)
    assert len(matches) == count, (
        f"expected {count} account(s) on brand domain {domain!r} c/o {operator!r}, found "
        f"{len(matches)}: {[(a.account_id, a.name) for a in matches]}"
    )


@then(parsers.parse('the account matching brand domain "{domain}" and operator "{operator}" is named "{name}"'))
def then_natural_key_account_is_named(ctx: dict, domain: str, operator: str, name: str) -> None:
    """Assert WHICH account survived on the key, not merely that one did.

    A refusal that dropped the original and kept the new row would leave exactly
    one account and pass the count assertion alone.
    """
    env = _env(ctx)
    matches = env.accounts_on_natural_key(domain=domain, operator=operator)
    assert [a.name for a in matches] == [name], (
        f"expected the key to still name {name!r}, got {[a.name for a in matches]}"
    )


@then(parsers.parse('the account "{name}" has brand domain "{domain}"'))
def then_account_has_brand_domain(ctx: dict, name: str, domain: str) -> None:
    """Assert account brand domain matches."""
    env = _env(ctx)
    account = env.get_account_from_db(name=name)
    assert account is not None, f"Account '{name}' not found"
    assert account.brand is not None, f"Account '{name}' has no brand"
    assert account.brand.domain == domain, f"Expected brand domain '{domain}', got '{account.brand.domain}'"


@then(parsers.parse('the database shows account "{name}" with billing "{billing}"'))
def then_db_account_billing(ctx: dict, name: str, billing: str) -> None:
    """Assert account billing field in DB."""
    env = _env(ctx)
    account = env.get_account_from_db(name=name)
    assert account is not None, f"Account '{name}' not found"
    assert account.billing == billing, f"Expected billing '{billing}', got '{account.billing}'"


@then(parsers.parse('the database shows account "{name}" with status "{status}"'))
def then_db_account_status(ctx: dict, name: str, status: str) -> None:
    """Assert account status in DB."""
    env = _env(ctx)
    account = env.get_account_from_db(name=name)
    assert account is not None, f"Account '{name}' not found"
    assert account.status == status, f"Expected status '{status}', got '{account.status}'"


@then(parsers.parse('the JSON response has "{key}" as true'))
def then_json_key_true(ctx: dict, key: str) -> None:
    """Assert JSON response key is true."""
    data = _require_admin_page(ctx).get_json()
    assert data[key] is True, f"Expected {key}=true, got {data.get(key)}"


@then(parsers.parse('the JSON response has "{key}" as false'))
def then_json_key_false(ctx: dict, key: str) -> None:
    """Assert JSON response key is false."""
    data = _require_admin_page(ctx).get_json()
    assert data[key] is False, f"Expected {key}=false, got {data.get(key)}"


@then(parsers.parse('the JSON response has "{key}" as "{value}"'))
def then_json_key_value(ctx: dict, key: str, value: str) -> None:
    """Assert JSON response key has specific value."""
    data = _require_admin_page(ctx).get_json()
    assert data[key] == value, f"Expected {key}='{value}', got '{data.get(key)}'"


@then(parsers.parse('the JSON response is the refusal "{error}"'))
def then_json_refusal(ctx: dict, error: str) -> None:
    """The whole body is the admin app's one JSON failure (``json_failure``) with *error*, and nothing else."""
    data = _require_admin_page(ctx).get_json()
    assert data == {"success": False, "error": error}, f"Expected the refusal {error!r}, got {data!r}"


@then(parsers.parse('the "{field}" control is not editable'))
def then_control_is_not_editable(ctx: dict, field: str) -> None:
    """Assert the form control for *field* is rendered disabled or readonly.

    Natural-key components must not be presented as editable: the repository
    refuses them, so an enabled control would invite an operator to make a change
    that is then silently dropped (salesagent-8sfr). Accepts either spelling —
    ``disabled`` for the checkbox, ``readonly`` for the text input — because they
    are the correct HTML for their respective control types.
    """
    html = _require_admin_page(ctx).data.decode()
    match = re.search(rf'<input[^>]*\bname="{re.escape(field)}"[^>]*>', html)
    assert match, f'No <input name="{field}"> found on the edit page'
    tag = match.group(0)
    assert "disabled" in tag or "readonly" in tag, (
        f'The "{field}" control is editable on the edit page: {tag}\n'
        "It is a natural-key component — the repository refuses to write it, so offering it as "
        "editable means an operator's change is silently discarded."
    )


@when(parsers.parse('the operator requests creative format templates for "{adapter}"'))
def when_format_templates_requested(ctx: dict, adapter: str) -> None:
    ctx["admin_page"] = _env(ctx).fetch("get", f"/api/formats/templates?adapter_type={adapter}")


@then(parsers.parse('the available creative format templates are exactly "{templates}"'))
def then_available_format_templates(ctx: dict, templates: str) -> None:
    response = _require_admin_page(ctx)
    assert response.status_code == 200
    assert set(response.get_json()["templates"]) == set(templates.split(","))
