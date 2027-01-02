"""Ad-server settings an operator posts: merged into the tenant's settings, validated, stored.

A principal's posted platform mappings are read here too (:func:`posted_platform_mappings`),
because whether each names an ad server this seller runs is a question for the seller's connections.

The one way posted values become an adapter's ``Settings`` and reach the settings store
(``adapter_factory.store_settings``), for every writer: the settings page, the GAM page, the
create-tenant form, signup, the tenant management API and the setup command. It knows no web
framework, so a command-line writer uses it as a route does. A refused value is an
:class:`~src.core.operator_errors.InvalidFormInput` naming the field the caller posted it under.
"""

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, overload

from pydantic import BaseModel, ValidationError

from src.adapters.base import AdapterModule, AdapterSettings
from src.core.adapter_factory import (
    UnknownAdServerError,
    default_settings,
    seller_connections,
    settings_for_edit,
    store_settings,
)
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.json_validators import PlatformMappingModel
from src.core.operator_errors import FormIssue, InvalidFormInput


def validated_form_document[M: BaseModel](
    model: type[M], field: str | None, document: object, *, posted_as: Mapping[str, str] | None = None
) -> M:
    """*document*, the value submitted as *field*, validated as *model*, or refused for *field*.

    The refusal carries one issue per error pydantic found (:meth:`FormIssue.from_validation_error`,
    which says what no *field* and *posted_as* mean): each names its location, never the
    submitted value.
    """
    try:
        return model.model_validate(document)
    except ValidationError as e:
        raise InvalidFormInput(*FormIssue.from_validation_error(field, e, document, posted_as=posted_as)) from e


def posted_settings(current: AdapterSettings, posted: Mapping[str, object], *, field: str | None) -> AdapterSettings:
    """*current* once *posted* is applied and validated, not stored.

    *posted* is merged setting by setting, so one it does not name keeps its value, and the
    adapter's ``Settings`` say what each may be and which names an operator posts
    (``AdapterSettings.posted_setting``): a name another ad server posts under, or a setting the
    seller's own work writes, is refused as any unknown name. *field* is the field that
    held *posted*, or None when its names are fields of the request itself.

    The adapter's ``POSTED_OAUTH_TOKEN`` posted blank or null removes the stored OAuth token and
    keeps any other credential (``without_oauth``): a service account's key can't be read back to
    be entered again. An ad server with no OAuth token has no such name, and refuses it as any other.

    Raises:
        InvalidFormInput: A value is refused, named as it was posted.
    """
    token_name = type(current).POSTED_OAUTH_TOKEN
    token = posted.get(token_name) if token_name is not None else None
    if (
        token_name is not None
        and token_name in posted
        and (token is None or (isinstance(token, str) and not token.strip()))
    ):
        # Validated with no credential, so every posted name and value is checked, the token's too.
        _merged(current, {**posted, token_name: None}, field=field)
        others = {name: value for name, value in posted.items() if name != token_name}
        return _merged(current, others, field=field).without_oauth()
    return _merged(current, posted, field=field)


def answered_settings(settings: AdapterSettings) -> dict[str, Any]:
    """Each setting *settings* are posted under a name for, by the first such name, with its value; never the OAuth token.

    Each value has its own setting's type, read by the setting's name.
    """
    first: dict[str, str] = {}
    for name, setting in type(settings).POSTED_NAMES.items():
        first.setdefault(setting, name)
    return {
        name: getattr(settings, setting) for setting, name in first.items() if name != type(settings).POSTED_OAUTH_TOKEN
    }


def _merged(current: AdapterSettings, posted: Mapping[str, object], *, field: str | None) -> AdapterSettings:
    """*current* with *posted* merged in by setting name, validated as its adapter's ``Settings``.

    Only the names the adapter declares an operator posts are taken (``AdapterSettings.posted_setting``):
    any other, a setting the seller's own work writes included, is refused as a name the settings do
    not accept. Names posted for one setting with different values are each refused, in name order,
    so the answer never depends on the order the names were sent in (a JSON client may reorder
    them).

    Raises:
        InvalidFormInput: A name is not taken, names disagree, or a value is refused.
    """
    settings_type = type(current)

    def location(name: str) -> str:
        return name if field is None else f"{field}.{name}"

    unknown: list[str] = []
    names_of: dict[str, dict[str, object]] = {}
    for name, value in posted.items():
        setting = settings_type.posted_setting(name)
        if setting is None:
            unknown.append(name)
        else:
            names_of.setdefault(setting, {})[name] = value
    disagreeing = sorted(
        name
        for names in names_of.values()
        if len({json.dumps(value, sort_keys=True, default=str) for value in names.values()}) > 1
        for name in names
    )
    issues = [FormIssue.refused_by(field or name, location(name), "additionalProperties") for name in unknown]
    issues += [FormIssue.refused_by(field or name, location(name), "not") for name in disagreeing]
    if issues:
        raise InvalidFormInput(*issues)
    posted_as = {setting: next(iter(names)) for setting, names in names_of.items()}
    changes = {setting: next(iter(names.values())) for setting, names in names_of.items()}
    return validated_form_document(settings_type, field, {**dict(current), **changes}, posted_as=posted_as)


def chosen_defaults(tenant_id: str, chosen: object, *, chosen_field: str = "adapter") -> AdapterSettings:
    """The defaults of the ad server the operator posted as *chosen_field*, for a tenant being created.

    Raises:
        InvalidFormInput: *chosen* names no ad server this seller runs.
    """
    with _refusing_unknown(chosen_field):
        return default_settings(tenant_id, str(chosen))


def new_tenant_settings(tenant_id: str, chosen: object, posted: Mapping[str, object]) -> AdapterSettings:
    """A tenant being created's settings: the defaults of the ad server *chosen*, with *posted* applied.

    *chosen* is the id posted as ``ad_server``.

    Raises:
        InvalidFormInput: *chosen* names no ad server this seller runs, or a value is refused.
    """
    return posted_settings(chosen_defaults(tenant_id, chosen, chosen_field="ad_server"), posted, field=None)


def posted_platform_mappings(tenant_id: str, posted: object, *, field: str) -> dict[str, dict[str, Any]]:
    """A principal's platform mappings as an operator posted them as *field*: the one way posted ones are read.

    The principal row's own check (``PlatformMappingModel``: at least one, none empty) knows no
    adapter, because the data layer imports none, so whether each key is an ad server the seller
    *tenant_id* runs is checked here, where the mappings come in: the ad servers of the seller's
    own connections, not every one the registry holds. A key none of them reads is refused, never
    stored. Reads the connections in a session of its own, so call it before opening one.

    Raises:
        InvalidFormInput: The mappings are not that shape, or a key names no ad server this seller runs.
        TenantNotConfiguredError: The seller has no ad server, or one the factory refuses (``seller_connections``).
    """
    mappings = validated_form_document(PlatformMappingModel, field, posted).root
    runs = {connection.adapter_id for connection in seller_connections(tenant_id)}
    if unknown := sorted(mappings.keys() - runs):
        raise InvalidFormInput(*(FormIssue.no_ad_server(field, f"{field}.{key}") for key in unknown))
    return mappings


@overload
def save_posted_settings[SettingsT: AdapterSettings](
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    module: AdapterModule[SettingsT],
    reconfigure: bool = False,
    replace: bool = False,
) -> SettingsT: ...
@overload
def save_posted_settings(
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    chosen: object = None,
    chosen_field: str = "adapter",
    reconfigure: bool = False,
    replace: bool = False,
) -> AdapterSettings: ...
def save_posted_settings(
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    module: AdapterModule[Any] | None = None,
    chosen: object = None,
    chosen_field: str = "adapter",
    reconfigure: bool = False,
    replace: bool = False,
) -> AdapterSettings:
    """Store the settings *posted* for the tenant of *adapter_configs*, and answer them all. The caller commits.

    The tenant's settings are read once, locked (``adapter_factory.settings_for_edit``, which says
    what each case means and refuses): the ad server the tenant runs, unless *module* names the one
    whose own route this is, or *chosen* is the id the operator posted as *chosen_field*. Then
    :func:`posted_settings`, and the one store. With *reconfigure*, the settings the adapter clears
    to set its connection up again (``RECONFIGURED_BY_CLEARING``) are cleared first. With
    *replace*, *posted* applies to the adapter's defaults instead of the stored settings, which are
    not read: an operator's deliberate replacement, as for a document that does not validate.

    Raises:
        InvalidFormInput: *chosen* names no ad server this seller runs, or a value is refused.
    """
    if chosen is not None:
        with _refusing_unknown(chosen_field):
            current = settings_for_edit(adapter_configs, chosen=str(chosen), replace=replace)
    elif module is not None:
        current = settings_for_edit(adapter_configs, module, replace=replace)
    else:
        current = settings_for_edit(adapter_configs, replace=replace)
    if reconfigure:
        # Cleared on the stored settings, not posted: a posted name for the same setting would be a
        # second name for it.
        current = current.model_copy(update=dict.fromkeys(type(current).RECONFIGURED_BY_CLEARING))
    settings = posted_settings(current, posted, field=field)
    store_settings(adapter_configs, settings)
    return settings


@contextmanager
def _refusing_unknown(chosen_field: str) -> Iterator[None]:
    """An ad server id the operator posted as *chosen_field* that no adapter runs, refused for that field."""
    try:
        yield
    except UnknownAdServerError as e:
        raise InvalidFormInput(FormIssue.no_ad_server(chosen_field)) from e
