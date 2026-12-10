"""GAM's detached connection document, including encrypted execution inputs."""

from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_core import PydanticCustomError

from src.core.adapter_types import ConnectionConfig
from src.core.exceptions import AdCPConfigurationError


class GAMConnectionConfig(ConnectionConfig):
    network_code: str | None = None
    trafficker_id: str | None = None
    auth_method: Literal["oauth", "service_account"] = "oauth"
    encrypted_refresh_token: str | None = Field(default=None, repr=False)
    encrypted_service_account_json: str | None = Field(default=None, repr=False)
    order_name_template: str | None = None
    line_item_name_template: str | None = None
    axe_include_key: str | None = None
    axe_exclude_key: str | None = None
    axe_macro_key: str | None = None
    custom_targeting_keys: dict[str, str] = Field(default_factory=dict)
    network_currency_code: str | None = None
    secondary_currency_codes: tuple[str, ...] = ()
    network_time_zone: str | None = None
    applied_team_ids: tuple[str, ...] = ()
    custom_targeting_value_ids: dict[str, dict[str, str]] = Field(default_factory=dict)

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
