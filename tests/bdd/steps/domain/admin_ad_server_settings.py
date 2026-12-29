"""BDD step definitions for BR-ADMIN-AD-SERVER-SETTINGS.

The settings page saves the seller's ad server through ``AdminAccountEnv``; the build reads
production's factory (``AdminAccountEnv.build_seller_ad_server``). The status Then is
``the page returns status`` from admin_accounts.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from src.adapters import ADAPTERS
from src.core.utils.encryption import Secret
from tests.bdd.steps.domain.admin_accounts import _datatable_to_form, _env, _require_admin_page
from tests.bdd.steps.domain.admin_inventory_profiles import IMAGE_300X250
from tests.factories.core import tenant_subdomain
from tests.helpers.admin_product_form import minimal_product_create_form

#: The posted fields the settings page's script sends as JSON booleans.
_FLAGS = {"mock_manual_approval", "gam_manual_approval"}


def _setting_text(settings: Any, path: str) -> str:
    """The setting at the dotted *path* of *settings*, as a table cell writes it."""
    value = settings
    for name in path.split("."):
        value = getattr(value, name)
    if isinstance(value, Secret):
        return value.reveal()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value)


def _settings_document(datatable: list) -> dict[str, Any]:
    """The table's settings as a document: a dotted field nests, "true"/"false" are booleans, and
    ``currencies`` is a comma-separated list."""
    document: dict[str, Any] = {}
    for path, text in _datatable_to_form(datatable).items():
        value: Any = text == "true" if text in ("true", "false") else text
        if path == "currencies":
            value = [code.strip() for code in text.split(",")]
        *parents, leaf = path.split(".")
        node = document
        for parent in parents:
            node = node.setdefault(parent, {})
        node[leaf] = value
    return document


@given(parsers.parse('the seller runs the "{adapter_type}" ad server'))
def given_seller_runs_ad_server(ctx: dict, adapter_type: str) -> None:
    _env(ctx).run_ad_server(adapter_type)


@given("the seller's stored ad-server settings do not validate")
def given_seller_settings_do_not_validate(ctx: dict) -> None:
    _env(ctx).store_unreadable_settings()


@then(parsers.parse('the seller\'s stored order name template is not "{template}"'))
def then_order_name_template_not_stored(ctx: dict, template: str) -> None:
    """The template the refused form posted was not stored: the refusal came before any write."""
    stored = _env(ctx).order_name_template_of()
    assert stored != template, f"the refused form's order name template {template!r} was stored"


@given(parsers.parse('the seller runs the "{adapter_type}" ad server with:'))
def given_seller_runs_ad_server_with(ctx: dict, adapter_type: str, datatable: list) -> None:
    settings = ADAPTERS[adapter_type].Settings.model_validate(_settings_document(datatable))
    _env(ctx).run_ad_server(adapter_type, settings)


@when(parsers.parse('the settings page saves the seller\'s ad server as "{adapter_type}" with:'))
def when_settings_page_saves_ad_server(ctx: dict, adapter_type: str, datatable: list) -> None:
    env = _env(ctx)
    posted = {
        field: value == "true" if field in _FLAGS else value for field, value in _datatable_to_form(datatable).items()
    }
    ctx["admin_page"] = env.post_adapter_update(env.tenant_id, {"adapter": adapter_type, **posted})


@when(parsers.parse("the settings page's form saves the seller's ad server with {posted}"))
def when_settings_form_saves_ad_server(ctx: dict, posted: str) -> None:
    ctx["admin_page"] = _env(ctx).submit_adapter_update(json.loads(posted))


@when(
    parsers.re(
        r'(?P<page>the adapter settings script|the settings page script) saves the seller\'s ad server as "(?P<adapter_type>[^"]+)"$'
    )
)
def when_script_saves_ad_server_choice(ctx: dict, page: str, adapter_type: str) -> None:
    env = _env(ctx)
    ctx["admin_page"] = (
        env.post_adapter_config({"adapter_type": adapter_type, "config": {}})
        if page == "the adapter settings script"
        else env.post_adapter_update(env.tenant_id, {"adapter": adapter_type})
    )


@given(
    parsers.parse(
        "Google creates service accounts, and before it answers the settings page saves the seller's "
        'ad server as "{adapter_type}" with:'
    )
)
def given_google_iam_answers_after_a_save(ctx: dict, adapter_type: str, datatable: list) -> None:
    env = _env(ctx)
    body = {"adapter": adapter_type, **_datatable_to_form(datatable)}
    env.serve_google_iam(before_answering=lambda: env.post_adapter_update_as_another_operator(body))


#: How a scenario names each route that creates a tenant, and the env call that asks it for one.
_CREATE_TENANT = {
    "the tenant management API": "create_tenant_by_management_api",
    "the create tenant form": "create_tenant_by_form",
    "signup": "create_tenant_by_signup",
}


@when(parsers.re(rf"(?P<route>{'|'.join(_CREATE_TENANT)}) is asked to create a tenant with (?P<posted>\{{.*\}})$"))
def when_route_asked_to_create_tenant(ctx: dict, route: str, posted: str) -> None:
    """Under a name of its own, which is how the Thens find the tenant, if one was stored."""
    ctx["admin_new_tenant_name"] = f"BDD_{uuid.uuid4().hex[:10]}"
    create = getattr(_env(ctx), _CREATE_TENANT[route])
    ctx["admin_page"] = create(ctx["admin_new_tenant_name"], json.loads(posted))


@then("that tenant is stored")
def then_new_tenant_stored(ctx: dict) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).tenant_id_named(ctx["admin_new_tenant_name"])
    assert ctx["admin_other_tenant_id"] is not None, (
        f"no tenant was stored; the route answered {_require_admin_page(ctx).status_code}"
    )


@then(parsers.parse('that tenant\'s one principal is mapped to the "{adapter_type}" ad server alone'))
def then_new_tenants_principal_mapped_to(ctx: dict, adapter_type: str) -> None:
    mappings = _env(ctx).principal_mappings_of(ctx["admin_other_tenant_id"])
    assert len(mappings) == 1, f"the tenant has {len(mappings)} principals, not one"
    assert list(mappings[0]) == [adapter_type], f"the principal is mapped to {sorted(mappings[0])}"


@then("that principal's advertiser on that ad server is still to be chosen")
def then_new_principals_advertiser_still_to_be_chosen(ctx: dict) -> None:
    (mapping,) = _env(ctx).principal_mappings_of(ctx["admin_other_tenant_id"])
    ((adapter_id, platform),) = mapping.items()
    assert platform == {"advertiser_id": ""}, f"the principal's {adapter_id} mapping is {platform}"


@then("that tenant has chosen no ad server")
def then_new_tenant_has_no_ad_server(ctx: dict) -> None:
    record = _env(ctx).ad_server_record_of(ctx["admin_other_tenant_id"])
    assert record is None, f"the tenant has the adapter_config record {record}"


@then(parsers.parse('that tenant\'s record names the "{adapter_type}" ad server, with no settings'))
def then_tenant_record_names_with_no_settings(ctx: dict, adapter_type: str) -> None:
    record = _env(ctx).ad_server_record_of(ctx["admin_other_tenant_id"])
    assert record == (adapter_type, {}), f"the tenant's adapter_config record is {record}"


@then("that tenant is not stored")
def then_new_tenant_not_stored(ctx: dict) -> None:
    assert _env(ctx).tenant_id_named(ctx["admin_new_tenant_name"]) is None


@given(
    parsers.re(
        r"another tenant of this seller, signed in to Google Ad Manager with (?P<credential>a service account|an OAuth token)$"
    )
)
def given_another_tenant_signed_in_to_gam(ctx: dict, credential: str) -> None:
    env = _env(ctx)
    ctx["admin_other_tenant_id"] = env.seed_tenant()
    env.onboard_gam(
        tenant_id=ctx["admin_other_tenant_id"],
        service_account_email="bdd-seller@bdd.iam.gserviceaccount.com" if credential == "a service account" else None,
    )


@given("that tenant holds a media buy whose package books one of its products")
def given_other_tenant_holds_booked_buy(ctx: dict) -> None:
    """An active buy of the other tenant; its package books a product the tenant holds (fk_media_packages_product)."""
    _env(ctx).seed_booked_buy(ctx["admin_other_tenant_id"])


@when("the tenant management API hard-deletes that tenant")
def when_management_api_hard_deletes_tenant(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).hard_delete_management_api_tenant(ctx["admin_other_tenant_id"])


@then("that tenant, its products, its media buys and their packages are gone")
def then_other_tenant_rows_gone(ctx: dict) -> None:
    """No row of the deleted tenant is left in the tenant, product, media buy or package tables."""
    rows = _env(ctx).tenant_rows(ctx["admin_other_tenant_id"])
    assert set(rows.values()) == {0}, f"the deleted tenant still holds rows: {rows}"


@when(parsers.parse("the tenant management API updates that tenant's ad server with {posted}"))
def when_management_api_updates_ad_server(ctx: dict, posted: str) -> None:
    ctx["admin_page"] = _env(ctx).put_management_api_tenant(
        ctx["admin_other_tenant_id"], {"adapter_config": json.loads(posted)}
    )


@then(parsers.re(r'(?P<whose>the seller|that tenant)\'s ad server is built as "(?P<adapter_type>[^"]+)" with:$'))
def then_ad_server_built_with(ctx: dict, whose: str, adapter_type: str, datatable: list) -> None:
    tenant_id = ctx["admin_other_tenant_id"] if whose == "that tenant" else None
    adapter_class, settings = _env(ctx).build_seller_ad_server(tenant_id)
    assert adapter_class is ADAPTERS[adapter_type].Adapter, (
        f"built {adapter_class.__name__}, not {adapter_type}'s adapter"
    )
    expected = _datatable_to_form(datatable)
    actual = {path: _setting_text(settings, path) for path in expected}
    assert actual == expected


@given(parsers.parse('another tenant of this seller named "{name}", whose ad server is "{adapter_type}"'))
def given_named_tenant_with_ad_server(ctx: dict, name: str, adapter_type: str) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(adapter_type=adapter_type, name=name)


@given(parsers.parse('another tenant of this seller named "{name}", with no ad server'))
def given_named_tenant_with_no_ad_server(ctx: dict, name: str) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(adapter_type=None, name=name)


@given(parsers.parse('another tenant of this seller named "{name}", whose stored ad-server settings do not validate'))
def given_named_tenant_with_unreadable_settings(ctx: dict, name: str) -> None:
    env = _env(ctx)
    ctx["admin_other_tenant_id"] = env.seed_tenant(name=name)
    env.store_unreadable_settings(ctx["admin_other_tenant_id"])


#: GAM's settings a tenant holds, by the half of the configuration the scenario names.
_GAM_HALVES = {
    "a network code and no credential": {"auth": None},
    "a credential and no network code": {"network_code": None},
    "a network code and a credential": {},
}


@given(
    parsers.re(
        r'another tenant of this seller named "(?P<name>[^"]+)", on Google Ad Manager with '
        r"(?P<half>a network code and no credential|a credential and no network code|a network code and a credential)$"
    )
)
def given_named_tenant_on_gam(ctx: dict, name: str, half: str) -> None:
    from src.adapters import gam
    from tests.factories.core import stand_in_gam_settings

    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(
        adapter_type=gam.ID, settings=stand_in_gam_settings(**_GAM_HALVES[half]), name=name
    )


@when("a visitor opens that tenant's landing page")
def when_visitor_opens_landing_page(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).open_landing_page(ctx["admin_other_tenant_id"])


@then(parsers.re(r"the landing page (?P<shows>shows|does not show) the pending configuration notice$"))
def then_landing_page_pending(ctx: dict, shows: str) -> None:
    page = _require_admin_page(ctx).data.decode()
    assert ("Pending Configuration" in page) is (shows == "shows"), page[:400]


@then(parsers.parse('the landing page names "{name}"'))
def then_landing_page_names(ctx: dict, name: str) -> None:
    page = _require_admin_page(ctx).data.decode()
    assert name in page, f"the landing page does not name {name!r}: {page[:400]}"


@then(parsers.parse('the landing page shows the "{refusal}" refusal'))
def then_landing_page_refusal(ctx: dict, refusal: str) -> None:
    from src.core import operator_errors

    page = _require_admin_page(ctx).data.decode()
    message = getattr(operator_errors, refusal).MESSAGE
    assert message in page, f"the landing page does not show {refusal}'s message: {page[:400]}"


@when("the operator opens the seller's settings page")
def when_open_settings_page(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).open_tenant_settings()


def _index_row_status(ctx: dict, name: str) -> Any:
    """The status cell of the tenant index's row for the tenant named *name*."""
    soup = BeautifulSoup(_require_admin_page(ctx).data, "html.parser")
    rows = [row for row in soup.find_all("tr") if row.find("strong", string=name)]
    assert len(rows) == 1, f"the index lists {len(rows)} rows for {name!r}"
    return rows[0].find_all("td")[2]


@then(parsers.parse('the tenant index shows "{name}" as configured'))
def then_index_row_configured(ctx: dict, name: str) -> None:
    status = _index_row_status(ctx, name)
    assert (status.find(class_="ad-server-refusal"), status.get_text(strip=True)) == (None, "✓ Configured")


@then(parsers.parse('the tenant index shows "{name}" refused with {code}'))
def then_index_row_refused(ctx: dict, name: str, code: str) -> None:
    refusal = _index_row_status(ctx, name).find(class_="ad-server-refusal")
    assert refusal is not None and refusal.get("data-error-code") == code, f"the row's status is {refusal}"


@then(parsers.parse("the settings page shows the ad server's refusal {code} above the ad-server chooser"))
def then_settings_page_shows_refusal(ctx: dict, code: str) -> None:
    soup = BeautifulSoup(_require_admin_page(ctx).data, "html.parser")
    refusals = [card.get("data-error-code") for card in soup.select("#adserver .ad-server-refusal")]
    assert refusals == [code], f"the ad-server section shows refusals {refusals}"


@given("the seller has a product")
def given_seller_has_product(ctx: dict) -> None:
    ctx["admin_own_product_id"] = _env(ctx).seed_own_product()


#: The seller's pages that need its ad server, by their path under ``/tenant/<id>``.
_AD_SERVER_PAGES = {
    "dashboard": "",
    "add product form": "/products/add",
    "product edit form": "/products/{product_id}/edit",
    "GAM reporting page": "/reporting",
    "targeting browser": "/targeting",
}


@when(parsers.re(rf"the operator opens the seller's (?P<page>{'|'.join(_AD_SERVER_PAGES)})$"))
def when_open_ad_server_page(ctx: dict, page: str) -> None:
    path = _AD_SERVER_PAGES[page].format(product_id=ctx.get("admin_own_product_id"))
    ctx["admin_page"] = _env(ctx).open_tenant_page(path)


@then("the targeting browser shows the AXE keys:")
def then_targeting_browser_shows_axe_keys(ctx: dict, datatable: list) -> None:
    """The keys the page hands its script, one hidden input per AXE key (``axe_<key>_key``)."""
    soup = BeautifulSoup(_require_admin_page(ctx).data, "html.parser")
    shown = {field["id"]: field.get("value") for field in soup.select('input[type="hidden"][id^="axe_"]')}
    expected = {f"axe_{key}_key": value for key, value in _named_rows(datatable).items()}
    assert shown == expected, f"the targeting browser shows the AXE keys {shown}"


@when(parsers.parse('the operator submits the add product form for "{selection}" with:'))
def when_submit_add_product_for_selection(ctx: dict, selection: str, datatable: list) -> None:
    """The add form at its minimum, selling *selection*, so what the seller does with it is the save itself."""
    form = minimal_product_create_form(
        selection, format_options=json.dumps(IMAGE_300X250), **_datatable_to_form(datatable)
    )
    ctx["admin_page"] = _env(ctx).submit_create_product(form)


@then(parsers.parse('product "{product_id}" is stored with no ad-server configuration'))
def then_product_stored_without_configuration(ctx: dict, product_id: str) -> None:
    config = _env(ctx).stored_implementation_config(product_id)
    assert not config, f"product {product_id!r} is stored with the ad-server configuration {config!r}"


@then(
    parsers.parse(
        'product "{product_id}" is stored with Google Ad Manager\'s line-item defaults and a {width:d}x{height:d} placeholder'
    )
)
def then_product_stored_with_gam_defaults(ctx: dict, product_id: str, width: int, height: int) -> None:
    """GAM's seeded line item: its type and priority are set, and one placeholder per slot the formats state."""
    config = _env(ctx).stored_implementation_config(product_id)
    assert config is not None, f"product {product_id!r} is stored with no ad-server configuration"
    assert config.get("line_item_type") and isinstance(config.get("priority"), int), f"no line-item defaults: {config}"
    assert config.get("creative_placeholders") == [
        {"width": width, "height": height, "expected_creative_count": 1, "is_native": False}
    ], f"the seeded placeholders are {config.get('creative_placeholders')!r}"


@then(parsers.re(r"the page links back to the seller's (?P<page>ad-server settings|dashboard)$"))
def then_page_links_back(ctx: dict, page: str) -> None:
    soup = BeautifulSoup(_require_admin_page(ctx).data, "html.parser")
    links = [a.get("href") for a in soup.find_all("a") if "Go Back" in a.get_text()]
    path = {"ad-server settings": "/settings/adapter", "dashboard": ""}[page]
    assert links == [f"/tenant/{_env(ctx).tenant_id}{path}"], f"the page links back to {links}"


@when("the settings page saves the seller's GAM configuration with:")
def when_gam_page_saves_seller_configuration(ctx: dict, datatable: list) -> None:
    env = _env(ctx)
    ctx["admin_page"] = env.fetch_tenant_route(env.tenant_id, "gam/configure", _datatable_to_form(datatable))


@when(parsers.parse("the adapter settings save the body {posted}"))
def when_adapter_settings_save_body(ctx: dict, posted: str) -> None:
    ctx["admin_page"] = _env(ctx).post_adapter_config(json.loads(posted))


def _named_rows(datatable: list) -> dict[str, str]:
    """A two-column table under a header row, as its first column's text to its second's."""
    return {str(name).strip(): str(value).strip() for name, value in datatable[1:]}


#: The network code the configured GAM sellers of a scenario are onboarded with.
_SELLERS_NETWORK_CODE = "11112222"


@given("the seller has other tenants:")
def given_other_tenants(ctx: dict, datatable: list) -> None:
    """Store each named tenant, on the ad server its row names: the id, then ``configured`` and ``inactive``."""
    env = _env(ctx)
    tenants = ctx.setdefault("admin_tenant_ids_by_name", {})
    for name, ad_server in _named_rows(datatable).items():
        adapter_type, *states = (part.strip() for part in ad_server.split(","))
        assert set(states) <= {"configured", "inactive"}, f"unknown tenant state in {ad_server!r}"
        tenant_id = env.seed_tenant(adapter_type=adapter_type, name=name, is_active="inactive" not in states)
        if "configured" in states:
            assert adapter_type == "google_ad_manager", f"only GAM is configured here, not {adapter_type!r}"
            env.onboard_gam(tenant_id=tenant_id, network_code=_SELLERS_NETWORK_CODE)
        tenants[name] = tenant_id


@when("the sync API lists the tenants it syncs")
def when_sync_api_lists_tenants(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).sync_tenants_by_api()


@when("the sync API reports its statistics")
def when_sync_api_reports_stats(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).sync_stats_by_api()


def _rows_of_those_tenants(ctx: dict, key: str, datatable: list) -> None:
    """The rows of the list *key* that are the scenario's tenants equal the table's, exactly.

    Each row is stated without ``tenant_id``, which is the named tenant's; ``{subdomain}`` is the
    named tenant's subdomain. A tenant the table doesn't name must not be in the list.
    """
    tenants: dict[str, str] = ctx["admin_tenant_ids_by_name"]
    named = {tenant_id: name for name, tenant_id in tenants.items()}
    listed = [row for row in _require_admin_page(ctx).get_json()[key] if row["tenant_id"] in named]
    actual = {named[row["tenant_id"]]: row for row in listed}
    assert len(actual) == len(listed), f"a tenant is listed twice in {key}: {listed}"
    expected = {
        name: {"tenant_id": tenants[name]} | json.loads(row.replace("{subdomain}", tenant_subdomain(tenants[name])))
        for name, row in _named_rows(datatable).items()
    }
    assert actual == expected


@then("the listed rows of those tenants are:")
def then_listed_rows(ctx: dict, datatable: list) -> None:
    _rows_of_those_tenants(ctx, "tenants", datatable)


@then("the stale rows of those tenants are:")
def then_stale_rows(ctx: dict, datatable: list) -> None:
    _rows_of_those_tenants(ctx, "stale_tenants", datatable)


@given("another tenant of this seller, on Google Ad Manager on a network its credentials reach")
def given_another_tenant_on_a_reached_gam_network(ctx: dict) -> None:
    env = _env(ctx)
    ctx["admin_other_tenant_id"] = env.seed_tenant()
    env.onboard_gam_on_a_network_it_reaches(tenant_id=ctx["admin_other_tenant_id"])


@when("the sync API syncs that tenant's inventory")
def when_sync_api_syncs_inventory(ctx: dict) -> None:
    body = {"sync_type": "inventory", "force": True}
    ctx["admin_page"] = _env(ctx).trigger_sync_by_api(ctx["admin_other_tenant_id"], body)


@when(parsers.parse('the sync API runs a "{sync_type}" sync of that tenant with "{field}" set to {limit:d}'))
def when_sync_api_runs_a_sync_with_a_limit(ctx: dict, sync_type: str, field: str, limit: int) -> None:
    body = {"sync_type": sync_type, "force": True, field: limit}
    ctx["admin_page"] = _env(ctx).trigger_sync_by_api(ctx["admin_other_tenant_id"], body)


@when(parsers.parse('the inventory page\'s sync of that tenant is asked for with "{field}" set to {limit:d}'))
def when_inventory_page_sync_asked_with_a_limit(ctx: dict, field: str, limit: int) -> None:
    body = {"mode": "incremental", "types": ["custom_targeting"], field: limit}
    ctx["admin_page"] = _env(ctx).start_inventory_sync_of(ctx["admin_other_tenant_id"], body)


@when(parsers.parse("the sync API is sent the body '{body}' for that tenant"))
def when_sync_api_sent_body(ctx: dict, body: str) -> None:
    ctx["admin_page"] = _env(ctx).trigger_sync_by_api(ctx["admin_other_tenant_id"], json.loads(body))


@then("the sync API's history of that tenant lists no sync job")
def then_sync_history_lists_no_job(ctx: dict) -> None:
    history = _env(ctx).sync_history_by_api(ctx["admin_other_tenant_id"])
    assert history.status_code == 200, f"Expected the history to answer 200, got {history.status_code}"
    answer = history.get_json()
    assert answer["total"] == 0 and answer["results"] == [], f"Expected no sync job, got {answer}"


@then("the sync job's summary loads the custom targeting values on demand, having fetched none")
def then_sync_summary_loads_values_on_demand(ctx: dict) -> None:
    targeting = _require_admin_page(ctx).get_json()["summary"]["custom_targeting"]
    assert targeting["values_fetched"] is False, f"Expected no values fetched, got {targeting}"
    assert targeting["total_values"] == 0, f"Expected no values fetched, got {targeting}"


@when(parsers.re(r"(?P<route>the sync API|the orders browser) runs that tenant's orders sync to completion$"))
def when_orders_sync_runs_to_completion(ctx: dict, route: str) -> None:
    ctx["admin_page"] = _env(ctx).complete_orders_sync(
        ctx["admin_other_tenant_id"], by_sync_api=route == "the sync API"
    )


@then(
    parsers.parse(
        "the JSON answer is that tenant's completed orders sync job, "
        'triggered by "{triggered_by}", as the status route answers it'
    )
)
def then_answer_is_completed_orders_job(ctx: dict, triggered_by: str) -> None:
    """The answer is the recorded orders job, completed, with the sync's order and line item counts.

    It equals what the sync API's status route answers for the same ``sync_id``, the one job shape.
    """
    env = _env(ctx)
    answer = _require_admin_page(ctx).get_json()
    tenant_id = ctx["admin_other_tenant_id"]
    expected = {"tenant_id": tenant_id, "sync_type": "orders", "status": "completed", "triggered_by": triggered_by}
    assert {key: answer.get(key) for key in expected} == expected, f"the answer is {answer}"
    summary = answer.get("summary") or {}
    counts = (summary.get("orders", {}).get("total"), summary.get("line_items", {}).get("total"))
    assert all(isinstance(count, int) for count in counts), f"the summary counts no orders and line items: {summary}"
    status = env.sync_status_by_api(answer["sync_id"])
    assert status.status_code == 200, f"the status route answered {status.status_code}"
    assert status.get_json() == answer, f"the status route answers {status.get_json()}, the sync answered {answer}"


@given(parsers.parse('that tenant\'s network holds order "{order_id}" with line item "{line_item_id}"'))
def given_network_holds_order(ctx: dict, order_id: str, line_item_id: str) -> None:
    _env(ctx).hold_gam_order(order_id=order_id, line_item_id=line_item_id)


@when("the sync API runs that tenant's full sync to completion")
def when_sync_api_runs_full_sync(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).complete_full_sync(ctx["admin_other_tenant_id"])


@then(
    parsers.parse(
        "the JSON answer is that tenant's completed full sync job, its orders summary counting "
        "{orders:d} order and {line_items:d} line item"
    )
)
def then_answer_is_completed_full_job(ctx: dict, orders: int, line_items: int) -> None:
    """The answer is the recorded full job, completed, whose summary carries the orders sync's counts."""
    answer = _require_admin_page(ctx).get_json()
    expected = {"tenant_id": ctx["admin_other_tenant_id"], "sync_type": "full", "status": "completed"}
    assert {key: answer.get(key) for key in expected} == expected, f"the answer is {answer}"
    summary = answer["summary"]["orders"]
    counts = (summary.get("orders", {}).get("total"), summary.get("line_items", {}).get("total"))
    assert counts == (orders, line_items), f"the orders summary counts {counts}, not {(orders, line_items)}: {summary}"


@then(
    parsers.parse(
        'the sync API answers that tenant\'s stored order "{order_id}" with the one line item "{line_item_id}"'
    )
)
def then_stored_order_has_line_item(ctx: dict, order_id: str, line_item_id: str) -> None:
    page = _env(ctx).order_by_api(ctx["admin_other_tenant_id"], order_id)
    assert page.status_code == 200, f"the order route answered {page.status_code}: {page.data!r}"
    order = page.get_json()
    assert order["order_id"] == order_id, f"the order route answered {order}"
    stored = [item["line_item_id"] for item in order["line_items"]]
    assert stored == [line_item_id], f"the stored order {order_id} has line items {stored}, not [{line_item_id!r}]"


@when("the GAM configuration page saves that tenant's service account key for a network it reaches")
def when_gam_configuration_saves_service_account(ctx: dict) -> None:
    env = _env(ctx)
    ctx["admin_page"] = env.save_gam_service_account_for_a_network_it_reaches(tenant_id=ctx["admin_other_tenant_id"])


@then("that tenant's GAM adapter, built from its saved settings, lists the advertiser that network holds")
def then_built_gam_adapter_lists_the_networks_advertiser(ctx: dict) -> None:
    """The real gam.Adapter the factory builds from the tenant's record, asked for the network's advertisers."""
    from src.adapters import gam

    env = _env(ctx)
    adapter = env.seller_adapter(ctx["admin_other_tenant_id"])
    assert type(adapter) is gam.Adapter, f"built {type(adapter).__name__}, not GAM's adapter"
    advertiser_id = env.advertiser_on_the_reached_network()
    listed = [advertiser.id for advertiser in adapter.list_advertisers(search_query=None)]
    assert advertiser_id in listed, f"Expected the advertiser {advertiser_id} among {listed}"


@then("the connection test lists the advertiser that network holds")
def then_connection_test_lists_the_networks_advertiser(ctx: dict) -> None:
    companies = _require_admin_page(ctx).get_json()["companies"]
    advertiser_id = _env(ctx).advertiser_on_the_reached_network()
    listed = [company for company in companies if company["id"] == advertiser_id]
    assert len(listed) == 1, f"Expected the advertiser {advertiser_id} once in {companies}"
    assert listed[0]["type"] == "ADVERTISER", listed[0]


def _settings_page(ctx: dict) -> BeautifulSoup:
    return BeautifulSoup(_require_admin_page(ctx).data, "html.parser")


@given(parsers.parse('the seller has an advertiser "{principal_id}" registered with the platform mappings {mappings}'))
def given_advertiser_with_mappings(ctx: dict, principal_id: str, mappings: str) -> None:
    _env(ctx).seed_principal(principal_id, platform_mappings=json.loads(mappings))


@then(parsers.parse('the settings page shows the ad-server cards "{ad_servers}", marking "{current}" current'))
def then_settings_page_ad_server_cards(ctx: dict, ad_servers: str, current: str) -> None:
    """The chooser's cards name exactly *ad_servers*, in order, and only *current*'s carries ``current``."""
    cards = _settings_page(ctx).select("#adserver .adapter-cards .adapter-card")
    assert [card.get("data-ad-server") for card in cards] == [name.strip() for name in ad_servers.split(",")]
    marked = [card.get("data-ad-server") for card in cards if "current" in card.get("class", [])]
    assert marked == [current], f"the cards marked current are {marked!r}"


@then(parsers.parse('the settings page shows advertiser "{principal_id}" with the platform badges "{badges}"'))
def then_settings_page_advertiser_badges(ctx: dict, principal_id: str, badges: str) -> None:
    """The advertiser's row in the advertisers table shows exactly *badges* in its platform mappings cell."""
    rows = [
        row
        for row in _settings_page(ctx).select("table tbody tr")
        if (code := row.select_one("td:nth-of-type(2) code")) is not None and code.get_text(strip=True) == principal_id
    ]
    assert len(rows) == 1, f"the advertisers table shows {len(rows)} rows for {principal_id!r}"
    shown = [badge.get_text(strip=True) for badge in rows[0].select("td:nth-of-type(4) .badge")]
    assert shown == [badges], f"advertiser {principal_id!r} shows the badges {shown!r}"


@then(parsers.parse("the settings page tells its script the seller {runs} Google Ad Manager"))
def then_settings_script_is_gam(ctx: dict, runs: str) -> None:
    """``#settings-config[data-is-gam]``, which the page's script branches on, says whether the seller runs GAM."""
    config = _settings_page(ctx).select_one("#settings-config")
    assert config is not None, "the settings page has no #settings-config element"
    expected = {"runs": "true", "does not run": "false"}[runs]
    assert config.get("data-is-gam") == expected, f"#settings-config carries data-is-gam={config.get('data-is-gam')!r}"


@then(parsers.parse("the settings page {marks} the Google Ad Manager card as the current ad server"))
def then_gam_card_current(ctx: dict, marks: str) -> None:
    """The GAM card carries the ``current`` class exactly when the page says the seller runs GAM."""
    card = _settings_page(ctx).select_one("#gam-adapter-card")
    assert card is not None, "the settings page has no Google Ad Manager card"
    expected = {"marks": True, "does not mark": False}[marks]
    assert ("current" in card.get("class", [])) is expected, f"the GAM card's classes are {card.get('class')!r}"


@then(parsers.parse("the settings page {shows} the inventory sync status"))
def then_inventory_sync_status(ctx: dict, shows: str) -> None:
    """The inventory section's GAM sync status block is rendered exactly when the seller runs GAM."""
    headings = [h3.get_text(strip=True) for h3 in _settings_page(ctx).select("#inventory h3")]
    expected = {"shows": True, "does not show": False}[shows]
    assert ("Inventory Sync Status" in headings) is expected, f"the inventory section's headings are {headings!r}"
