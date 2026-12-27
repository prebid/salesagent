"""Ad-server settings an operator posts: merged into the tenant's settings, validated, stored.

A principal's posted platform mappings are read here too (:func:`posted_platform_mappings`),
because whether each names an ad server this seller runs is a question for the adapter registry.

The one way posted values become an adapter's ``Settings`` and reach the settings store
(``adapter_factory.store_settings``), for every writer: the settings page, the GAM page, the
create-tenant form, signup, the tenant management API and the setup command. It knows no web
framework, so a command-line writer uses it as a route does. A refused value is an
:class:`~src.core.operator_errors.InvalidFormInput` naming the field the caller posted it under.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, overload

from pydantic import BaseModel, ValidationError

from src.adapters.base import AdapterModule, AdapterSettings
from src.core.adapter_factory import (
    UnknownAdServerError,
    default_settings,
    registered_adapter_ids,
    settings_for_edit,
    store_settings,
)
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.json_validators import PlatformMappingModel
from src.core.operator_errors import FormIssue, InvalidFormInput

#: The names the settings page, the create-tenant form, signup and the tenant management API post
#: ad-server settings under, with the setting each one is. They stay until the admin views are
#: rendered from the settings themselves (#2529); a name that is not here is the setting's own.
POSTED_SETTINGS = {
    "gam_network_code": "network_code",
    "gam_trafficker_id": "trafficker_id",
    "gam_refresh_token": "auth",
    "gam_manual_approval_required": "manual_approval_required",
    "gam_manual_approval": "manual_approval_required",
    "mock_manual_approval": "manual_approval_required",
}

#: The name an OAuth token is posted under. Posted blank or null, it removes the stored token alone
#: (:func:`posted_settings`).
OAUTH_TOKEN = "gam_refresh_token"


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
    adapter's ``Settings`` say what each may be. *field* is the field that held *posted*, or None
    when its names are fields of the request itself.

    An :data:`OAUTH_TOKEN` posted blank or null removes the stored OAuth token and keeps any other
    credential (``without_oauth``): a service account's key can't be read back to be entered again.
    An ad server with no OAuth token has no such setting, and refuses its name as any other.

    Raises:
        InvalidFormInput: A value is refused, named as it was posted.
    """
    token = posted.get(OAUTH_TOKEN)
    if OAUTH_TOKEN in posted and (token is None or (isinstance(token, str) and not token.strip())):
        # Validated with no credential, so every posted name and value is checked, the token's too.
        _merged(current, {**posted, OAUTH_TOKEN: None}, field=field)
        others = {name: value for name, value in posted.items() if name != OAUTH_TOKEN}
        return _merged(current, others, field=field).without_oauth()
    return _merged(current, posted, field=field)


def _merged(current: AdapterSettings, posted: Mapping[str, object], *, field: str | None) -> AdapterSettings:
    """*current* with *posted* merged in by setting name, validated as its adapter's ``Settings``."""
    posted_as = {POSTED_SETTINGS.get(name, name): name for name in posted}
    changes = {POSTED_SETTINGS.get(name, name): value for name, value in posted.items()}
    return validated_form_document(type(current), field, {**dict(current), **changes}, posted_as=posted_as)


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


def posted_platform_mappings(posted: object, *, field: str) -> dict[str, dict[str, Any]]:
    """A principal's platform mappings as an operator posted them as *field*: the one way posted ones are read.

    The principal row's own check (``PlatformMappingModel``: at least one, none empty) knows no
    adapter, because the data layer imports none, so whether each key is an ad server this seller
    runs is checked here, where the mappings come in. A key no adapter reads is refused, never
    stored.

    Raises:
        InvalidFormInput: The mappings are not that shape, or a key names no ad server this seller runs.
    """
    mappings = validated_form_document(PlatformMappingModel, field, posted).root
    if unknown := sorted(mappings.keys() - registered_adapter_ids()):
        raise InvalidFormInput(*(FormIssue.no_ad_server(field, f"{field}.{key}") for key in unknown))
    return mappings


@overload
def save_posted_settings[SettingsT: AdapterSettings](
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    module: AdapterModule[SettingsT],
) -> SettingsT: ...
@overload
def save_posted_settings(
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    chosen: object = None,
    chosen_field: str = "adapter",
) -> AdapterSettings: ...
def save_posted_settings(
    adapter_configs: AdapterConfigRepository,
    posted: Mapping[str, object],
    *,
    field: str | None,
    module: AdapterModule[Any] | None = None,
    chosen: object = None,
    chosen_field: str = "adapter",
) -> AdapterSettings:
    """Store the settings *posted* for the tenant of *adapter_configs*, and answer them all. The caller commits.

    The tenant's settings are read once, locked (``adapter_factory.settings_for_edit``, which says
    what each case means and refuses): the ad server the tenant runs, unless *module* names the one
    whose own route this is, or *chosen* is the id the operator posted as *chosen_field*. Then
    :func:`posted_settings`, and the one store.

    Raises:
        InvalidFormInput: *chosen* names no ad server this seller runs, or a value is refused.
    """
    if chosen is not None:
        with _refusing_unknown(chosen_field):
            current = settings_for_edit(adapter_configs, chosen=str(chosen))
    elif module is not None:
        current = settings_for_edit(adapter_configs, module)
    else:
        current = settings_for_edit(adapter_configs)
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
