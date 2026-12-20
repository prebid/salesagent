"""Google Ad Manager's settings: what a seller configures to connect its GAM network.

One document per ``adapter_config`` record (docs/design/ad-server-boundary.md, "Adapters and their
settings"). The credential is one field with two variants, so a record cannot hold an OAuth token
and a service-account key at once, or an auth method that disagrees with its credential.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.adapters.base import AdapterSettings
from src.core.utils.encryption import Secret


def usable_client_email(key_data: object) -> str | None:
    """The key document's ``client_email`` if it is a usable address, stripped; else ``None``.

    The one rule :meth:`ServiceAccount.for_key` and the admin-UI validator
    (``_service_account_key_issue``) apply, so the email stored with a key and the one the
    validator accepts cannot disagree: a non-blank string, stripped. Anything else -- absent,
    blank, null, non-string, or a document that is not a JSON object -- is ``None``.
    """
    if not isinstance(key_data, dict):
        return None
    client_email = key_data.get("client_email")
    if isinstance(client_email, str) and client_email.strip():
        return client_email.strip()
    return None


class OAuth(BaseModel):
    """Sign-in with a Google user's OAuth refresh token."""

    model_config = ConfigDict(extra="forbid")

    method: Literal["oauth"] = "oauth"
    refresh_token: Secret

    @classmethod
    def for_token(cls, refresh_token: str) -> OAuth:
        """The credential for the refresh token *refresh_token*, encrypted."""
        return cls(refresh_token=Secret.encrypt(refresh_token))


class ServiceAccount(BaseModel):
    """Sign-in as a Google Cloud service account, with its key.

    ``client_email`` is the key's own ``client_email``, read when the key is stored, so a
    page can show which account the publisher adds to its network without decrypting the key.
    """

    model_config = ConfigDict(extra="forbid")

    method: Literal["service_account"] = "service_account"
    key_json: Secret
    client_email: str | None = None

    @classmethod
    def for_key(cls, key_json: str) -> ServiceAccount:
        """The credential for the key document *key_json*, encrypted, with its ``client_email``."""
        try:
            key_data = json.loads(key_json)
        except json.JSONDecodeError:
            key_data = None
        return cls(key_json=Secret.encrypt(key_json), client_email=usable_client_email(key_data))


Auth = Annotated[OAuth | ServiceAccount, Field(discriminator="method")]


class Settings(AdapterSettings):
    """Google Ad Manager's settings.

    ``custom_targeting_key_ids`` is a cache the inventory sync writes, not operator input: each
    custom-targeting key name the seller uses, with GAM's id for it, so a buy resolves the key
    without a GAM call.
    """

    network_code: str | None = None
    trafficker_id: str | None = None
    auth: Auth | None = None
    network_currency: str | None = Field(default=None, description="ISO 4217; read from the network")
    secondary_currencies: list[str] = Field(default_factory=list, description="ISO 4217; read from the network")
    network_timezone: str | None = None
    order_name_template: str | None = None
    line_item_name_template: str | None = None
    axe_include_key: str | None = None
    axe_exclude_key: str | None = None
    axe_macro_key: str | None = None
    custom_targeting_key_ids: dict[str, str] = Field(default_factory=dict)

    def is_configured(self) -> bool:
        """A network code and a credential."""
        return bool(self.network_code) and self.auth is not None

    def supported_currencies(self) -> frozenset[str] | None:
        """The network's currency and its secondary currencies; any currency before the
        network's currency is known."""
        if not self.network_currency:
            return None
        return frozenset({self.network_currency, *self.secondary_currencies})
