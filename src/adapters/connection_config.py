"""Typed connection values and the temporary read-only legacy reader seam."""

from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from src.core.adapter_types import ConnectionConfig
from src.core.exceptions import AdCPConfigurationError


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
