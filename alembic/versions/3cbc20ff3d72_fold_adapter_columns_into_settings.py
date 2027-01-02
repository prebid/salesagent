"""fold every per-adapter column of adapter_config into its settings document

Revision ID: 3cbc20ff3d72
Revises: 5b1e7c2d9a40
Create Date: 2026-12-18

Each adapter declares its settings as its module's ``Settings`` (#2523,
docs/design/ad-server-boundary.md, "Adapters and their settings"), and an ``adapter_config``
record stores them as one document, ``config_json``. This revision moves every per-adapter
column into that document and drops the columns. The record keeps ``tenant_id``,
``adapter_type``, ``config_json`` and its timestamps.

UPGRADE, per record, by ``adapter_type``:

* ``google_ad_manager``: ``gam.Settings``. The credential is one field with two variants. The
  record's auth method picks the variant when its credential is stored, as the adapter read it;
  otherwise the stored credential is the variant. A record holding both keeps the one its
  method names: the adapter never read the other. Ciphertext is copied as it is.
* ``mock``: ``mock.Settings``. The document keeps the mock's ``test_behavior``, the one key of
  it the mock reads; ``mock_manual_approval_required`` joins it. Any other key is dropped,
  because ``mock.Settings`` refuses a document that holds one: an older settings form stored
  ``dry_run``, which the mock stopped reading. The GAM network currencies, which the currency
  gate read off any record, become the mock's ``currencies``.
* any other value (the removed adapters, which return as their own pull requests): every
  non-null per-adapter column, under its column name, so nothing is lost when that adapter
  returns. A ``kevel_api_key`` or ``triton_api_key``, stored in plain text, is encrypted on the
  way, so the upgrade needs ``ENCRYPTION_KEY`` when one is stored.

A per-adapter column that names another adapter than the record's (a GAM column on a mock
record, other than the currencies) was read by nothing for that record and is not carried.

The same upgrade folds each principal's flat ``<x>_advertiser_id`` keys, which an older form
wrote, under the adapter's id: ``{"gam_advertiser_id": "9"}`` becomes
``{"google_ad_manager": {"advertiser_id": "9"}}``, the one form every reader looks at
(``src/core/platform_mappings.py``). The advertiser main booked with is the one kept: main
preferred a nested advertiser to a flat key, but GAM's booking read only the nested
``advertiser_id``, so an empty or null one, or a nested ``id`` or ``company_id`` beside the flat
key, books with the flat key, which becomes the nested ``advertiser_id``. A flat key that names
no advertiser goes.

The upgrade stops before any write when a record names an ``adapter_type`` outside the two
registered adapters and the removed ones, listing each such tenant (``_refuse_unplaced_ids``).

DOWNGRADE leaves the principals' nested advertisers, which main's reader looks at first. It
recreates the columns with their previous types and defaults and writes each value
back from the document, decrypting the removed adapters' API keys, and leaves in the document
only what it held before: the mock's ``test_behavior`` and any key the previous model did not
read from a column. A key the upgrade dropped was read by nothing and does not return.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3cbc20ff3d72"
down_revision: str | Sequence[str] | None = "5b1e7c2d9a40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GAM = "google_ad_manager"
_MOCK = "mock"

#: Each GAM column and the ``gam.Settings`` field it becomes. The credential columns are
#: handled apart (``_gam_auth``).
_GAM_FIELDS = {
    "gam_network_code": "network_code",
    "gam_trafficker_id": "trafficker_id",
    "gam_network_currency": "network_currency",
    "gam_secondary_currencies": "secondary_currencies",
    "gam_network_timezone": "network_timezone",
    "gam_manual_approval_required": "manual_approval_required",
    "gam_order_name_template": "order_name_template",
    "gam_line_item_name_template": "line_item_name_template",
    "axe_include_key": "axe_include_key",
    "axe_exclude_key": "axe_exclude_key",
    "axe_macro_key": "axe_macro_key",
    "custom_targeting_keys": "custom_targeting_key_ids",
}
_GAM_AUTH_COLUMNS = ("gam_auth_method", "gam_refresh_token", "gam_service_account_json", "gam_service_account_email")
_KEVEL_TRITON = (
    "kevel_network_id",
    "kevel_api_key",
    "kevel_manual_approval_required",
    "triton_station_id",
    "triton_api_key",
)
_PLAINTEXT_KEYS = ("kevel_api_key", "triton_api_key")

#: Every dropped column, with what the downgrade recreates it as.
_COLUMNS: dict[str, dict[str, Any]] = {
    "gam_network_code": {"type_": sa.String(50)},
    "gam_refresh_token": {"type_": sa.Text()},
    "gam_service_account_json": {"type_": sa.Text()},
    "gam_service_account_email": {"type_": sa.String(255)},
    "gam_auth_method": {"type_": sa.String(50), "nullable": False, "server_default": "oauth"},
    "gam_trafficker_id": {"type_": sa.String(50)},
    "gam_network_currency": {"type_": sa.String(3)},
    "gam_secondary_currencies": {"type_": postgresql.JSONB()},
    "gam_network_timezone": {"type_": sa.String(100)},
    "gam_manual_approval_required": {"type_": sa.Boolean(), "server_default": sa.false()},
    "gam_order_name_template": {"type_": sa.String(500)},
    "gam_line_item_name_template": {"type_": sa.String(500)},
    "axe_include_key": {"type_": sa.String(100)},
    "axe_exclude_key": {"type_": sa.String(100)},
    "axe_macro_key": {"type_": sa.String(100)},
    "custom_targeting_keys": {"type_": postgresql.JSONB(), "nullable": False, "server_default": sa.text("'{}'::jsonb")},
    "kevel_network_id": {"type_": sa.String(50)},
    "kevel_api_key": {"type_": sa.String(100)},
    "kevel_manual_approval_required": {"type_": sa.Boolean(), "server_default": sa.false()},
    "mock_manual_approval_required": {"type_": sa.Boolean(), "nullable": False, "server_default": sa.false()},
    "triton_station_id": {"type_": sa.String(50)},
    "triton_api_key": {"type_": sa.String(100)},
}


#: Each flat advertiser key main's reader fell back to, and the adapter id it was read for: a frozen
#: copy of main's ``_OLD_FIELD_MAP`` and ``ADAPTER_PLATFORM_MAP``. A migration is a snapshot, so
#: these ids are not a second registry. The removed adapters' keys are folded too, so their
#: principals are ready when those adapters return.
_FLAT_ADVERTISER_KEYS = {
    "gam_advertiser_id": _GAM,
    "kevel_advertiser_id": "kevel",
    "triton_advertiser_id": "triton",
    "broadstreet_advertiser_id": "broadstreet",
    "mock_advertiser_id": _MOCK,
}

#: The nested fields main booked an adapter's advertiser from, before it fell back to the flat key.
#: GAM's booking path read ``advertiser_id`` alone (``adapter_helpers.py`` at fef4bfa4d), so a
#: nested ``id`` or ``company_id`` beside a flat ``gam_advertiser_id`` never booked; every other
#: adapter read through main's resolver, which took the first of these three.
_BOOKED_FIELDS = {_GAM: ("advertiser_id",)}
_ADVERTISER_FIELDS = ("advertiser_id", "id", "company_id")


def _folded_mappings(mappings: dict[str, Any]) -> dict[str, Any]:
    """*mappings* with each flat advertiser key moved to the nested ``advertiser_id``, as main booked it.

    The reader after the fold takes ``advertiser_id`` first, so the advertiser main booked with is
    the one it answers.
    """
    folded = dict(mappings)
    for flat_key, adapter_id in _FLAT_ADVERTISER_KEYS.items():
        if flat_key not in folded:
            continue
        value = folded.pop(flat_key)
        nested = folded.get(adapter_id)
        nested = nested if isinstance(nested, dict) else {}
        if any(nested.get(field) for field in _BOOKED_FIELDS.get(adapter_id, _ADVERTISER_FIELDS)) or not value:
            continue  # main booked with the nested advertiser, or the flat key named none
        folded[adapter_id] = {**nested, "advertiser_id": value}
    return folded


def _fold_flat_advertiser_keys() -> None:
    """Rewrite every principal whose mapping holds a flat advertiser key (:func:`_folded_mappings`)."""
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT tenant_id, principal_id, platform_mappings FROM principals")).all()
    for tenant_id, principal_id, mappings in rows:
        if not isinstance(mappings, dict) or mappings.keys().isdisjoint(_FLAT_ADVERTISER_KEYS):
            continue
        bind.execute(
            sa.text(
                "UPDATE principals SET platform_mappings = CAST(:mappings AS jsonb) "
                "WHERE tenant_id = :tenant_id AND principal_id = :principal_id"
            ),
            {"mappings": json.dumps(_folded_mappings(mappings)), "tenant_id": tenant_id, "principal_id": principal_id},
        )


def _rows(columns: Sequence[str]) -> list[dict[str, Any]]:
    """Every record, with ``tenant_id``, ``adapter_type``, ``config_json`` and *columns*."""
    selected = ", ".join(("tenant_id", "adapter_type", "config_json", *columns))
    return [dict(row) for row in op.get_bind().execute(sa.text(f"SELECT {selected} FROM adapter_config")).mappings()]


def _gam_auth(row: dict[str, Any]) -> dict[str, Any] | None:
    """The ``gam.Settings.auth`` variant the record's credential columns hold, ciphertext as it is."""
    service_account = (
        {
            "method": "service_account",
            "key_json": row["gam_service_account_json"],
            "client_email": row["gam_service_account_email"],
        }
        if row["gam_service_account_json"]
        else None
    )
    oauth = {"method": "oauth", "refresh_token": row["gam_refresh_token"]} if row["gam_refresh_token"] else None
    preferred, other = (
        (service_account, oauth) if row["gam_auth_method"] == "service_account" else (oauth, service_account)
    )
    return preferred or other


def _gam_document(row: dict[str, Any]) -> dict[str, Any]:
    document = {field: row[column] for column, field in _GAM_FIELDS.items() if row[column] is not None}
    document["manual_approval_required"] = bool(row["gam_manual_approval_required"])
    auth = _gam_auth(row)
    if auth is not None:
        document["auth"] = auth
    return document


def _mock_document(row: dict[str, Any]) -> dict[str, Any]:
    document: dict[str, Any] = {"manual_approval_required": bool(row["mock_manual_approval_required"])}
    if test_behavior := (row["config_json"] or {}).get("test_behavior"):
        document["test_behavior"] = test_behavior
    if row["gam_network_currency"]:
        document["currencies"] = [row["gam_network_currency"], *(row["gam_secondary_currencies"] or [])]
    return document


def _fernet() -> Any:
    """Fernet over ENCRYPTION_KEY, read here: a revision depends on no application code that can change.

    Called only when a plain-text key is there to encrypt or decrypt, so a database with none needs
    no key, as with the application's own helper this replaces.
    """
    import os

    from cryptography.fernet import Fernet

    key = os.environ.get("ENCRYPTION_KEY")
    if not key:
        raise RuntimeError(
            "ENCRYPTION_KEY is not set: this revision encrypts the removed adapters' plain-text API keys"
        )
    return Fernet(key.encode())


def _other_document(row: dict[str, Any]) -> dict[str, Any]:
    document = dict(row["config_json"] or {})
    for column in (*_GAM_FIELDS, *_GAM_AUTH_COLUMNS, *_KEVEL_TRITON):
        value = row[column]
        if value is None or value in ({}, [], False) or (column == "gam_auth_method" and value == "oauth"):
            continue
        document[column] = _fernet().encrypt(value.encode()).decode() if column in _PLAINTEXT_KEYS else value
    return document


def _write_document(tenant_id: str, document: dict[str, Any]) -> None:
    op.get_bind().execute(
        sa.text("UPDATE adapter_config SET config_json = CAST(:document AS jsonb) WHERE tenant_id = :tenant_id"),
        {"document": json.dumps(document), "tenant_id": tenant_id},
    )


#: Every ``adapter_type`` this revision places: the two registered adapters and the removed
#: ones, whose columns it keeps under their names. A frozen copy, as ``_FLAT_ADVERTISER_KEYS``.
_PLACED_IDS = frozenset({_GAM, _MOCK, "kevel", "triton", "triton_digital", "broadstreet", "xandr"})


def _refuse_unplaced_ids() -> None:
    """Stop before any write when a record names an ``adapter_type`` this revision cannot place.

    Such a record has no settings model to fold into, and guessing one would book on an ad server
    the seller never chose. The operator re-points each listed record, then runs the upgrade again.
    """
    rows = op.get_bind().execute(sa.text("SELECT tenant_id, adapter_type FROM adapter_config")).all()
    unplaced = sorted((tenant_id, adapter_type) for tenant_id, adapter_type in rows if adapter_type not in _PLACED_IDS)
    if unplaced:
        listed = ", ".join(f"{tenant_id} ({adapter_type!r})" for tenant_id, adapter_type in unplaced)
        raise RuntimeError(
            f"adapter_config records name an ad server this revision cannot place: {listed}. "
            "Set each record's adapter_type to google_ad_manager or mock, then upgrade again."
        )


def upgrade() -> None:
    """Write each record's settings document from its columns, drop the columns, and fold the
    principals' flat advertiser keys. Stops first when a record names an id it cannot place."""
    _refuse_unplaced_ids()
    for row in _rows([*_GAM_FIELDS, *_GAM_AUTH_COLUMNS, *_KEVEL_TRITON, "mock_manual_approval_required"]):
        if row["adapter_type"] == _GAM:
            document = _gam_document(row)
        elif row["adapter_type"] == _MOCK:
            document = _mock_document(row)
        else:
            document = _other_document(row)
        _write_document(row["tenant_id"], document)
    for column in _COLUMNS:
        op.drop_column("adapter_config", column)
    _fold_flat_advertiser_keys()


def _gam_columns(document: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {column: document.pop(field, None) for column, field in _GAM_FIELDS.items()}
    values["gam_manual_approval_required"] = bool(values["gam_manual_approval_required"])
    values["custom_targeting_keys"] = values["custom_targeting_keys"] or {}
    auth = document.pop("auth", None) or {}
    values["gam_auth_method"] = auth.get("method", "oauth")
    values["gam_refresh_token"] = auth.get("refresh_token")
    values["gam_service_account_json"] = auth.get("key_json")
    values["gam_service_account_email"] = auth.get("client_email")
    return values


def _mock_columns(document: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {"mock_manual_approval_required": bool(document.pop("manual_approval_required", False))}
    currencies = document.pop("currencies", None)
    if currencies:
        values["gam_network_currency"] = currencies[0]
        values["gam_secondary_currencies"] = currencies[1:]
    return values


def _other_columns(document: dict[str, Any]) -> dict[str, Any]:
    values = {
        column: document.pop(column)
        for column in (*_GAM_FIELDS, *_GAM_AUTH_COLUMNS, *_KEVEL_TRITON)
        if column in document
    }
    for column in _PLAINTEXT_KEYS:
        if values.get(column):
            values[column] = _fernet().decrypt(values[column].encode()).decode()
    return values


_JSON_COLUMNS = ("gam_secondary_currencies", "custom_targeting_keys")


def downgrade() -> None:
    """Recreate the columns and write each value back from the record's document."""
    for column, spec in _COLUMNS.items():
        op.add_column(
            "adapter_config",
            sa.Column(
                column, spec["type_"], nullable=spec.get("nullable", True), server_default=spec.get("server_default")
            ),
        )
    for row in _rows([]):
        document = dict(row["config_json"] or {})
        if row["adapter_type"] == _GAM:
            values = _gam_columns(document)
        elif row["adapter_type"] == _MOCK:
            values = _mock_columns(document)
        else:
            values = _other_columns(document)
        assignments = ", ".join(
            f"{column} = CAST(:{column} AS jsonb)" if column in _JSON_COLUMNS else f"{column} = :{column}"
            for column in values
        )
        params = {
            column: json.dumps(value) if column in _JSON_COLUMNS and value is not None else value
            for column, value in values.items()
        }
        op.get_bind().execute(
            sa.text(
                f"UPDATE adapter_config SET {assignments + ', ' if assignments else ''}config_json = CAST(:document AS jsonb) WHERE tenant_id = :tenant_id"
            ),
            {**params, "document": json.dumps(document), "tenant_id": row["tenant_id"]},
        )
