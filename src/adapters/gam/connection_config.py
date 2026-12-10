"""GAM's detached connection document, including encrypted execution inputs."""

from collections.abc import Mapping, MutableMapping
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, AliasPath, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from src.adapters.connection_config import ManagedConnection
from src.core.adapter_types import ConnectionConfig
from src.core.exceptions import AdCPConfigurationError


def _legacy(name: str) -> AliasChoices:
    return AliasChoices(name, AliasPath("legacy_values", "gam_" + name), AliasPath("config_document", name))


class GAMManagedConnection(ManagedConnection):
    """Translate operator inputs to the persisted GAM connection columns."""

    def signup_fields(
        self, form: Mapping[str, str], state: MutableMapping[str, Any]
    ) -> tuple[dict[str, Any], str | None]:
        if not state.get("gam_oauth_completed"):
            return {}, None
        fields = {
            "gam_refresh_token": state.pop("gam_refresh_token"),
            "gam_network_code": state.pop("gam_network_code", None),
        }
        state.pop("gam_oauth_completed", None)
        return fields, None

    def settings_fields(self, data: Mapping[str, Any], *, is_json: bool) -> dict[str, Any]:
        changes = super().settings_fields(data, is_json=is_json)
        if is_json and data.get("action") == "edit_config":
            changes.update(gam_network_code=None, gam_trafficker_id=None)
        names = {field.column: field.column for field in self.fields if not field.boolean}
        names.update(
            order_name_template="gam_order_name_template", line_item_name_template="gam_line_item_name_template"
        )
        for key, column in names.items():
            if value := (data.get(key) or "").strip():
                changes[column] = value
        if is_json:
            if currency := (data.get("network_currency") or "").strip():
                changes["gam_network_currency"] = currency[:3].upper()
            secondary = data.get("secondary_currencies")
            if isinstance(secondary, list) and (
                currencies := [str(code).strip()[:3].upper() for code in secondary if code]
            ):
                changes["gam_secondary_currencies"] = currencies
            if timezone := (data.get("network_timezone") or "").strip():
                changes["gam_network_timezone"] = timezone[:100]
        return changes


class GAMConnectionConfig(ConnectionConfig):
    model_config = ConfigDict(validate_by_name=True)

    network_code: str | None = Field(default=None, validation_alias=_legacy("network_code"))
    trafficker_id: str | None = Field(default=None, validation_alias=_legacy("trafficker_id"))
    auth_method: Literal["oauth", "service_account"] = Field(default="oauth", validation_alias=_legacy("auth_method"))
    encrypted_refresh_token: str | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "encrypted_refresh_token",
            AliasPath("legacy_values", "gam_refresh_token"),
            AliasPath("config_document", "encrypted_refresh_token"),
        ),
    )
    encrypted_service_account_json: str | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "encrypted_service_account_json",
            AliasPath("legacy_values", "gam_service_account_json"),
            AliasPath("config_document", "encrypted_service_account_json"),
        ),
    )
    order_name_template: str | None = Field(default=None, validation_alias=_legacy("order_name_template"))
    line_item_name_template: str | None = Field(default=None, validation_alias=_legacy("line_item_name_template"))
    axe_include_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "axe_include_key",
            AliasPath("legacy_values", "axe_include_key"),
            AliasPath("config_document", "axe_include_key"),
        ),
    )
    axe_exclude_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "axe_exclude_key",
            AliasPath("legacy_values", "axe_exclude_key"),
            AliasPath("config_document", "axe_exclude_key"),
        ),
    )
    axe_macro_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "axe_macro_key", AliasPath("legacy_values", "axe_macro_key"), AliasPath("config_document", "axe_macro_key")
        ),
    )
    custom_targeting_keys: dict[str, str] = Field(
        default_factory=dict,
        validation_alias=AliasChoices(
            "custom_targeting_keys",
            AliasPath("legacy_values", "custom_targeting_keys"),
            AliasPath("config_document", "custom_targeting_keys"),
        ),
    )

    network_time_zone: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "network_time_zone",
            AliasPath("legacy_values", "gam_network_timezone"),
            AliasPath("config_document", "network_time_zone"),
        ),
    )
    applied_team_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices("applied_team_ids", AliasPath("config_document", "applied_team_ids")),
    )
    custom_targeting_value_ids: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        validation_alias=AliasChoices(
            "custom_targeting_value_ids", AliasPath("config_document", "custom_targeting_value_ids")
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _legacy_null_defaults(cls, sources: object) -> object:
        # Normalize only measured legacy-column defaults. The canonical document
        # never participates in this operation and retains its declared types.
        if not isinstance(sources, Mapping) or "legacy_values" not in sources:
            return sources
        legacy = sources["legacy_values"]
        defaults: dict[str, object] = {
            name: default
            for name, default in (("gam_auth_method", "oauth"), ("custom_targeting_keys", {}))
            if name in legacy and legacy[name] is None
        }
        if not defaults:
            return sources
        return {**sources, "legacy_values": {**legacy, **defaults}}

    @field_validator("network_time_zone")
    @classmethod
    def _valid_time_zone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise PydanticCustomError("timezone", "Invalid IANA time zone") from error
        return value

    @property
    def credential_field(self) -> str:
        if self.auth_method == "service_account" and self.encrypted_service_account_json:
            return "encrypted_service_account_json"
        return "encrypted_refresh_token"

    def execution_credential(self) -> tuple[str, str]:
        """Materialize only the selected legacy credential at live initialization."""
        from src.core.utils.encryption import decrypt_api_key

        ciphertext = getattr(self, self.credential_field)
        if not ciphertext:
            raise AdCPConfigurationError(field="authentication")
        try:
            plaintext = decrypt_api_key(ciphertext)
        except ValueError as error:
            raise AdCPConfigurationError(field="authentication", internal_detail=error) from error
        if not plaintext:
            raise AdCPConfigurationError(field="authentication")
        return (
            "service_account_json" if self.credential_field == "encrypted_service_account_json" else "refresh_token",
            plaintext,
        )
