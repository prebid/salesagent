"""Typed connection values and the temporary read-only legacy reader seam."""

from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from src.core.adapter_types import ConnectionConfig
from src.core.exceptions import AdCPConfigurationError


@dataclass(frozen=True)
class ManagedConnectionField:
    """One writable legacy column, with its internal name and public read projection."""

    column: str
    legacy_name: str | None = None
    presence_key: str | None = None
    presence_column: str | None = None
    boolean: bool = False


@dataclass(frozen=True)
class ManagedConnection:
    """Connection fields and initial advertiser mappings for management and provisioning."""

    fields: tuple[ManagedConnectionField, ...] = ()
    principal_platform: str = "mock"
    management_advertiser: str = "default"
    provisioning_advertiser_template: str | None = None
    settings_review: tuple[str, str] | None = None
    operator_creation: tuple[str, ...] = ()
    signup_required: tuple[str, ...] = ()
    incomplete_signup_message: str | None = None

    def signup_fields(
        self, form: Mapping[str, str], state: MutableMapping[str, Any]
    ) -> tuple[dict[str, Any], str | None]:
        fields = {name: form.get(name, "").strip() for name in self.signup_required}
        if not all(fields.values()):
            return {}, self.incomplete_signup_message
        return fields, None

    def settings_fields(self, data: Mapping[str, Any], *, is_json: bool) -> dict[str, Any]:
        if self.settings_review is None:
            return {}
        key, column = self.settings_review
        return {column: data.get(key, False) if is_json else data.get(key) == "on"}

    def principal_mapping(self, advertiser_id: str | None = None) -> dict[str, dict[str, str]]:
        value = self.management_advertiser if advertiser_id is None else advertiser_id
        return {self.principal_platform: {"advertiser_id": value}}

    def provisioning_principal_mapping(self, tenant_id: str) -> dict[str, dict[str, str]]:
        if self.provisioning_advertiser_template is None:
            return {}
        return self.principal_mapping(self.provisioning_advertiser_template.format(tenant_id=tenant_id))

    def supplied_fields(self, data: Mapping[str, Any], *, operator_form: bool = False) -> dict[str, Any]:
        columns = self.operator_creation if operator_form else (field.column for field in self.fields)
        return {column: data[column] for column in columns if column in data}


def managed_connection(adapter_type: str | None) -> ManagedConnection:
    from src.adapters import ADAPTER_REGISTRY, AdServerAdapter

    adapter = ADAPTER_REGISTRY.get(adapter_type.lower()) if adapter_type else None
    return adapter.managed_connection if adapter else AdServerAdapter.managed_connection


class ConnectionConfigView(Mapping[str, Any]):
    """Let legacy readers access declared fields without copying the typed value."""

    def __init__(self, value: ConnectionConfig):
        self.value = value

    def __getitem__(self, key: str) -> object:
        if key not in type(self.value).model_fields:
            raise KeyError(key)
        return getattr(self.value, key)

    def __iter__(self) -> Iterator[str]:
        return iter(type(self.value).model_fields)

    def __len__(self) -> int:
        return len(type(self.value).model_fields)


class ConnectionReadiness(BaseModel):
    """Missing live inputs; planning does not require execution credentials."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    missing_fields: tuple[str, ...] = ()

    @property
    def configured(self) -> bool:
        return not self.missing_fields


def decode_connection_config(
    stored_adapter_key: str,
    config_document: Mapping[str, object],
    legacy_values: Mapping[str, object],
) -> tuple[str, ConnectionConfig]:
    """Project the actual persisted sources using the selected adapter's schema.

    Credentials remain encrypted here. Only live credential initialization may
    decrypt them; a snapshot or sandbox planner never needs plaintext.
    """
    from src.adapters import get_adapter_class

    adapter = get_adapter_class(stored_adapter_key)
    schema = adapter.connection_config_class
    if schema is None:
        raise AdCPConfigurationError()
    try:
        sources = {"config_document": config_document, "legacy_values": legacy_values}
        config = schema.model_validate(sources, extra="ignore")
    except ValidationError as error:
        raise AdCPConfigurationError(internal_detail=error) from error
    return adapter.key, config
