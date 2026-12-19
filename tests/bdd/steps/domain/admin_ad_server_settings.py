"""BDD step definitions for BR-ADMIN-AD-SERVER-SETTINGS.

The settings page saves the seller's ad server through ``AdminAccountEnv``; the build reads
production's factory (``AdminAccountEnv.build_seller_ad_server``). The status Then is
``the page returns status`` from admin_accounts.
"""

from __future__ import annotations

from typing import Any

from pytest_bdd import given, parsers, then, when

from src.adapters import ADAPTERS
from src.core.utils.encryption import Secret
from tests.bdd.steps.domain.admin_accounts import _datatable_to_form, _env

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
    return str(value)


@given(parsers.parse('the seller runs the "{adapter_type}" ad server'))
def given_seller_runs_ad_server(ctx: dict, adapter_type: str) -> None:
    _env(ctx).spell_adapter_type(adapter_type)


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
