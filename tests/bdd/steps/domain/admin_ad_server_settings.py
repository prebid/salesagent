"""BDD step definitions for BR-ADMIN-AD-SERVER-SETTINGS.

The settings page saves the seller's ad server through ``AdminAccountEnv``; the build reads
production's factory (``AdminAccountEnv.build_seller_ad_server``). The status Then is
``the page returns status`` from admin_accounts.
"""

from __future__ import annotations

from typing import Any

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from src.adapters import ADAPTERS
from src.core.utils.encryption import Secret
from tests.bdd.steps.domain.admin_accounts import _datatable_to_form, _env, _require_admin_page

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
    _env(ctx).spell_adapter_type(adapter_type)


@given(parsers.parse('the seller runs the "{adapter_type}" ad server with:'))
def given_seller_runs_ad_server_with(ctx: dict, adapter_type: str, datatable: list) -> None:
    settings = ADAPTERS[adapter_type].Settings.model_validate(_settings_document(datatable))
    _env(ctx).spell_adapter_type(adapter_type, settings)


@when(parsers.parse('the settings page saves the seller\'s ad server as "{adapter_type}" with:'))
def when_settings_page_saves_ad_server(ctx: dict, adapter_type: str, datatable: list) -> None:
    env = _env(ctx)
    posted = {
        field: value == "true" if field in _FLAGS else value for field, value in _datatable_to_form(datatable).items()
    }
    ctx["admin_page"] = env.post_adapter_update(env.tenant_id, {"adapter": adapter_type, **posted})


@then(parsers.parse('the seller\'s ad server is built as "{adapter_type}" with:'))
def then_ad_server_built_with(ctx: dict, adapter_type: str, datatable: list) -> None:
    adapter_class, settings = _env(ctx).build_seller_ad_server()
    assert adapter_class is ADAPTERS[adapter_type].Adapter, (
        f"built {adapter_class.__name__}, not {adapter_type}'s adapter"
    )
    expected = _datatable_to_form(datatable)
    actual = {path: _setting_text(settings, path) for path in expected}
    assert actual == expected


@given(parsers.parse('another tenant of this seller named "{name}", whose ad server is "{adapter_type}"'))
def given_named_tenant_with_ad_server(ctx: dict, name: str, adapter_type: str) -> None:
    _env(ctx).seed_tenant(adapter_type=adapter_type, name=name)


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


@when("the operator opens the seller's dashboard")
def when_open_dashboard(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).open_tenant_dashboard()


@then("the page links back to the seller's ad-server settings")
def then_page_links_to_ad_server_settings(ctx: dict) -> None:
    soup = BeautifulSoup(_require_admin_page(ctx).data, "html.parser")
    links = [a.get("href") for a in soup.find_all("a") if "Go Back" in a.get_text()]
    assert links == [f"/tenant/{_env(ctx).tenant_id}/settings/adapter"], f"the page links back to {links}"
