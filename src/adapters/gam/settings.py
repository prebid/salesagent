"""Google Ad Manager's settings: what a seller configures to connect its GAM network.

One document per ``adapter_config`` record (docs/design/ad-server-boundary.md, "Adapters and their
settings"). The credential is one field with two variants, so a record cannot hold an OAuth token
and a service-account key at once, or an auth method that disagrees with its credential.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from src.adapters.base import AdapterSettings, AxeKeys, ConnectionSummary
from src.core.exceptions import AdCPConfigurationError
from src.core.utils.encryption import Secret


def usable_client_email(key_data: object) -> str | None:
    """The key document's ``client_email`` if it is a usable address, stripped; else ``None``.

    A non-blank string, stripped. Anything else -- absent, blank, null, non-string, or a document
    that is not a JSON object -- is ``None``.
    """
    if not isinstance(key_data, dict):
        return None
    client_email = key_data.get("client_email")
    if isinstance(client_email, str) and client_email.strip():
        return client_email.strip()
    return None


#: The fields a service-account key document holds that signing in reads.
_KEY_FIELDS = ("type", "project_id", "private_key_id", "private_key", "client_email")

#: No email address is longer than 254 characters (RFC 5321).
_MAX_CLIENT_EMAIL = 255


def service_account_key_issue(key_json: str) -> str | None:
    """What is wrong with the service-account key document *key_json*, or ``None`` when it can be stored.

    The one rule for a key: :meth:`ServiceAccount.for_key` refuses a key it names, and the admin
    form shows its text for the field the key was pasted in. Its ``client_email`` is stored with
    the key and shown to the operator, who adds it to the network, so an empty or null one is
    refused rather than stored.
    """
    try:
        key_data = json.loads(key_json)
    except json.JSONDecodeError:
        return "Invalid JSON format in service account JSON"
    if not isinstance(key_data, dict):
        return "Service account JSON must be a JSON object"
    if missing := [field for field in _KEY_FIELDS if field not in key_data]:
        return f"Service account JSON missing required fields: {', '.join(missing)}"
    if key_data.get("type") != "service_account":
        return "Service account JSON must be of type 'service_account'"
    client_email = usable_client_email(key_data)
    if not client_email:
        return "Service account JSON client_email must not be empty"
    if len(client_email) > _MAX_CLIENT_EMAIL:
        return "Service account JSON client_email is too long"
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
        """The credential for the key document *key_json*, encrypted, with its ``client_email``.

        The one constructor of a stored key, so no writer stores a key the seller can't sign in with.

        Raises:
            AdCPConfigurationError: :func:`service_account_key_issue` names what is wrong with the key.
        """
        if service_account_key_issue(key_json) is not None:
            raise AdCPConfigurationError(field="auth")
        return cls(key_json=Secret.encrypt(key_json), client_email=usable_client_email(json.loads(key_json)))


def _auth_value(value: object) -> object:
    """A string is an OAuth refresh token, which is how a form and an API post one.

    A blank one is left as it is, a string, which no credential is, so it is refused: read as no
    credential, it would drop a stored service account's key, which can't be read back. A writer
    that removes the OAuth token says so (``posted_settings``, ``Settings.without_oauth``).
    """
    if not isinstance(value, str) or not value.strip():
        return value
    return OAuth.for_token(value.strip())


def _text_value(value: object) -> object:
    """A string without the space around it; a blank one is no value."""
    return (value.strip() or None) if isinstance(value, str) else value


def _currency_value(value: object) -> object:
    """A currency as its code is written, in capitals; a blank one is none. ``CurrencyCode`` then
    refuses anything but three letters, never cutting a value to three ("US Dollar" would become
    "US ", and refuse every buy in dollars)."""
    return (value.strip().upper() or None) if isinstance(value, str) else value


def _without_blanks(value: object) -> object:
    return [item for item in value if _text_value(item) is not None] if isinstance(value, list) else value


# What each setting may be, for whoever sets it: a form, an API or a script.

Auth = Annotated[OAuth | ServiceAccount, Field(discriminator="method")]

#: Text the seller enters. GAM's ids are numbers, so a number is taken as its digits.
Text = Annotated[Annotated[str, Field(coerce_numbers_to_str=True)] | None, BeforeValidator(_text_value)]
#: An ISO 4217 code: three capital letters.
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Currency = Annotated[CurrencyCode, BeforeValidator(_currency_value)]


class Settings(AdapterSettings):
    """Google Ad Manager's settings.

    ``custom_targeting_key_ids`` is a cache the inventory sync writes, not operator input: each
    custom-targeting key name the seller uses, with GAM's id for it, so a buy resolves the key
    without a GAM call.
    """

    POSTED_NAMES: ClassVar[Mapping[str, str]] = {
        "gam_network_code": "network_code",
        "gam_trafficker_id": "trafficker_id",
        "gam_refresh_token": "auth",
        "gam_manual_approval_required": "manual_approval_required",
        "gam_manual_approval": "manual_approval_required",
    }
    POSTED_OAUTH_TOKEN: ClassVar[str] = "gam_refresh_token"
    POSTED_NETWORK_ID: ClassVar[str] = "gam_network_code"
    RECONFIGURED_BY_CLEARING: ClassVar[tuple[str, ...]] = ("network_code", "trafficker_id")
    POSTED_AS_NAMED: ClassVar[tuple[str, ...]] = (
        "network_code",
        "trafficker_id",
        "order_name_template",
        "line_item_name_template",
        "network_currency",
        "secondary_currencies",
        "network_timezone",
        "axe_include_key",
        "axe_exclude_key",
        "axe_macro_key",
    )

    network_code: Text = None
    trafficker_id: Text = None
    auth: Annotated[Auth | None, BeforeValidator(_auth_value)] = None
    network_currency: Annotated[CurrencyCode | None, BeforeValidator(_currency_value)] = Field(
        default=None, description="ISO 4217; read from the network"
    )
    secondary_currencies: Annotated[list[Currency], BeforeValidator(_without_blanks)] = Field(
        default_factory=list, description="ISO 4217; read from the network"
    )
    network_timezone: Text = None
    order_name_template: Text = None
    line_item_name_template: Text = None
    axe_include_key: Text = None
    axe_exclude_key: Text = None
    axe_macro_key: Text = None
    custom_targeting_key_ids: dict[str, str] = Field(default_factory=dict)

    def connection_summary(self) -> ConnectionSummary:
        """The network code, and how the credential signs in."""
        return ConnectionSummary(network_id=self.network_code, sign_in_method=self.auth.method if self.auth else None)

    def axe_keys(self) -> AxeKeys:
        """The custom-targeting keys the seller set for AXE segments."""
        return AxeKeys(include=self.axe_include_key, exclude=self.axe_exclude_key, macro=self.axe_macro_key)

    def stored_refresh_token(self) -> str:
        """The OAuth refresh token on file, revealed; ``""`` when the seller signs in otherwise."""
        return self.auth.refresh_token.reveal() if isinstance(self.auth, OAuth) else ""

    def service_account_email(self) -> str | None:
        """The email of the service account these settings hold, or ``None`` when they hold none."""
        return self.auth.client_email if isinstance(self.auth, ServiceAccount) else None

    def is_configured(self) -> bool:
        """A network code and a credential."""
        return bool(self.network_code) and self.auth is not None

    def without_oauth(self) -> Self:
        """These settings with no OAuth token. A service account's key is kept: it is another
        credential, and the seller can't read it back to enter it again."""
        return self.model_copy(update={"auth": None}) if isinstance(self.auth, OAuth) else self

    def supported_currencies(self) -> frozenset[str] | None:
        """The network's currency and its secondary currencies; any currency before the
        network's currency is known."""
        if not self.network_currency:
            return None
        return frozenset({self.network_currency, *self.secondary_currencies})
