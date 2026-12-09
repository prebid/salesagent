"""Broadstreet adapter configuration schemas.

Defines connection and product configuration for the admin UI schema system.
"""

from collections.abc import Mapping

from pydantic import AliasChoices, AliasPath, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from src.adapters.base import BaseConnectionConfig, BaseProductConfig


class BroadstreetConnectionConfig(BaseConnectionConfig):
    """Connection configuration for Broadstreet API.

    Stored in AdapterConfig.config_json at the tenant level.
    """

    model_config = ConfigDict(validate_by_name=True)

    network_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("network_id", AliasPath("config_document", "network_id")),
        description="Broadstreet network ID",
        json_schema_extra={"ui_order": 1},
    )
    base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("base_url", AliasPath("config_document", "base_url")),
        description="Broadstreet API base URL",
    )
    api_key: str | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices("api_key", AliasPath("config_document", "api_key")),
        description="Broadstreet API access token",
        json_schema_extra={"secret": True, "ui_order": 2},
    )

    @model_validator(mode="before")
    @classmethod
    def refuse_legacy_advertiser_binding(cls, value: object) -> object:
        if isinstance(value, Mapping):
            document = value.get("config_document", value)
            if isinstance(document, Mapping) and document.get("default_advertiser_id") is not None:
                raise PydanticCustomError(
                    "legacy_advertiser_binding", "Convert the stored advertiser binding to a selected account"
                )
        return value


class BroadstreetProductConfig(BaseProductConfig):
    """Product-level configuration for Broadstreet.

    Stored in Product.implementation_config. Controls how campaigns
    are created in Broadstreet when a media buy is executed.
    """

    # Zone targeting (core Broadstreet concept)
    targeted_zone_ids: list[str] = Field(
        default_factory=list,
        description="Broadstreet zone IDs to target",
        json_schema_extra={"ui_component": "zone_selector"},
    )

    # Pricing
    cost_type: str = Field(
        default="CPM",
        description="Pricing model: CPM or FLAT_RATE",
        json_schema_extra={"enum": ["CPM", "FLAT_RATE"]},
    )

    # Delivery settings
    delivery_rate: str = Field(
        default="EVEN",
        description="Delivery pacing",
        json_schema_extra={"enum": ["EVEN", "FRONTLOADED", "ASAP"]},
    )
    frequency_cap: int | None = Field(
        default=None,
        ge=1,
        description="Max impressions per user per day",
    )

    # Ad format settings
    ad_format: str = Field(
        default="display",
        description="Primary ad format",
        json_schema_extra={"enum": ["display", "html", "text"]},
    )
    allow_html_creatives: bool = Field(
        default=True,
        description="Allow HTML/JavaScript creatives",
    )
    allow_text_creatives: bool = Field(
        default=True,
        description="Allow text-only creatives",
    )
