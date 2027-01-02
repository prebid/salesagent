"""Revision 3cbc20ff3d72 folds every per-adapter column of adapter_config into its settings document.

Each adapter's settings are its module's ``Settings``, stored as one document in ``config_json``
(#2523). The upgrade writes each record's document from its columns and drops them; the
downgrade recreates the columns and writes them back. This module is the revision's only
grading: the integration suite builds its schema with ``Base.metadata.create_all``, so nothing
else executes a migration's SQL.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import inspect, text

from src.adapters import gam, mock
from src.core.platform_mappings import resolve_advertiser_id
from src.core.utils.encryption import decrypt_api_key, encrypt_api_key
from tests.integration.migration_helpers import (
    reset_to_revision,
    run_alembic_downgrade,
    run_alembic_upgrade,
    seed_tenant,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_REVISION = "3cbc20ff3d72"
_PREVIOUS = "5b1e7c2d9a40"

_SA_KEY = json.dumps({"type": "service_account", "client_email": "sa@example.iam.gserviceaccount.com"})


@pytest.fixture
def at_previous(migration_db, monkeypatch):
    """The database at the revision before this one, with a GAM, a mock, a Kevel and a Triton record."""
    engine, db_url = reset_to_revision(
        migration_db, revision=_PREVIOUS, tenant_id="t_gam_oauth", tenant_name="GAM OAuth", subdomain="mig-gam-oauth"
    )
    token = encrypt_api_key("refresh-token")
    key = encrypt_api_key(_SA_KEY)
    with engine.begin() as conn:
        for tenant_id in ("t_gam_sa", "t_mock", "t_kevel", "t_triton"):
            seed_tenant(conn, tenant_id, ad_server=None)
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, gam_network_code, gam_trafficker_id, "
                "gam_refresh_token, gam_auth_method, gam_network_currency, gam_secondary_currencies, "
                "gam_network_timezone, gam_manual_approval_required, gam_order_name_template, "
                "gam_line_item_name_template, axe_include_key, axe_exclude_key, axe_macro_key, "
                "custom_targeting_keys) VALUES ('t_gam_oauth', 'google_ad_manager', '123456', '777', :token, "
                "'oauth', 'EUR', '[\"USD\"]'::jsonb, 'Europe/Berlin', true, 'Order {po_number}', "
                "'LI {product_name}', 'axe_in', 'axe_out', 'axe_macro', '{\"axe_in\": \"11\"}'::jsonb)"
            ),
            {"token": token},
        )
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, gam_network_code, gam_auth_method, "
                "gam_service_account_json, gam_service_account_email) VALUES ('t_gam_sa', 'google_ad_manager', "
                "'654321', 'service_account', :key, 'sa@example.iam.gserviceaccount.com')"
            ),
            {"key": key},
        )
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, mock_manual_approval_required, "
                "gam_network_currency, gam_secondary_currencies, config_json) VALUES ('t_mock', 'mock', true, "
                "'GBP', '[\"USD\"]'::jsonb, "
                '\'{"test_behavior": {"fail_on_create": true}, "dry_run": false}\'::jsonb)'
            )
        )
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, kevel_network_id, kevel_api_key, "
                "kevel_manual_approval_required) VALUES ('t_kevel', 'kevel', 'net-1', 'plain-api-key', true)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, triton_station_id, triton_api_key) "
                "VALUES ('t_triton', 'triton', 'station-7', 'plain-triton-key')"
            )
        )
    return engine, db_url, token, key


def _documents(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT tenant_id, config_json FROM adapter_config")).all())


def test_the_upgrade_writes_each_records_settings_and_drops_the_columns(at_previous):
    engine, db_url, token, key = at_previous

    run_alembic_upgrade(db_url, _REVISION)

    documents = _documents(engine)
    oauth = gam.Settings.model_validate(documents["t_gam_oauth"])
    assert oauth.network_code == "123456"
    assert oauth.trafficker_id == "777"
    assert oauth.auth is not None and oauth.auth.method == "oauth"
    assert oauth.auth.refresh_token.ciphertext == token, "the ciphertext is copied as it is"
    assert oauth.supported_currencies() == frozenset({"EUR", "USD"})
    assert oauth.network_timezone == "Europe/Berlin"
    assert oauth.manual_approval_required is True
    assert (oauth.order_name_template, oauth.line_item_name_template) == ("Order {po_number}", "LI {product_name}")
    assert (oauth.axe_include_key, oauth.axe_exclude_key, oauth.axe_macro_key) == ("axe_in", "axe_out", "axe_macro")
    assert oauth.custom_targeting_key_ids == {"axe_in": "11"}

    service_account = gam.Settings.model_validate(documents["t_gam_sa"])
    assert service_account.auth is not None and service_account.auth.method == "service_account"
    assert service_account.auth.key_json.ciphertext == key
    assert service_account.auth.client_email == "sa@example.iam.gserviceaccount.com"

    # The record held a ``dry_run`` the mock once read, which its settings refuse.
    mock_settings = mock.Settings.model_validate(documents["t_mock"])
    assert mock_settings.manual_approval_required is True
    assert mock_settings.test_behavior is not None and mock_settings.test_behavior.fail_on_create is True
    assert mock_settings.supported_currencies() == frozenset({"GBP", "USD"})

    kevel = documents["t_kevel"]
    assert kevel["kevel_network_id"] == "net-1"
    assert kevel["kevel_manual_approval_required"] is True
    assert decrypt_api_key(kevel["kevel_api_key"]) == "plain-api-key", "the plain-text key is encrypted on the way"

    triton = documents["t_triton"]
    assert triton["triton_station_id"] == "station-7"
    assert decrypt_api_key(triton["triton_api_key"]) == "plain-triton-key", "the plain-text key is encrypted on the way"

    with engine.connect() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("adapter_config")}
    assert columns == {"tenant_id", "adapter_type", "config_json", "created_at", "updated_at"}


def test_the_downgrade_restores_the_columns(at_previous):
    engine, db_url, token, key = at_previous
    run_alembic_upgrade(db_url, _REVISION)

    run_alembic_downgrade(db_url, _PREVIOUS)

    with engine.connect() as conn:
        rows = {
            row["tenant_id"]: row
            for row in conn.execute(
                text(
                    "SELECT tenant_id, gam_network_code, gam_trafficker_id, gam_refresh_token, gam_auth_method, "
                    "gam_service_account_json, gam_service_account_email, gam_network_currency, "
                    "gam_secondary_currencies, gam_manual_approval_required, gam_order_name_template, "
                    "axe_include_key, custom_targeting_keys, mock_manual_approval_required, kevel_network_id, "
                    "kevel_api_key, kevel_manual_approval_required, triton_station_id, triton_api_key, config_json "
                    "FROM adapter_config"
                )
            ).mappings()
        }
    oauth = rows["t_gam_oauth"]
    assert (oauth["gam_network_code"], oauth["gam_trafficker_id"]) == ("123456", "777")
    assert (oauth["gam_refresh_token"], oauth["gam_auth_method"]) == (token, "oauth")
    assert (oauth["gam_network_currency"], oauth["gam_secondary_currencies"]) == ("EUR", ["USD"])
    assert oauth["gam_manual_approval_required"] is True
    assert oauth["gam_order_name_template"] == "Order {po_number}"
    assert oauth["axe_include_key"] == "axe_in"
    assert oauth["custom_targeting_keys"] == {"axe_in": "11"}
    assert oauth["config_json"] == {}

    service_account = rows["t_gam_sa"]
    assert (service_account["gam_auth_method"], service_account["gam_service_account_json"]) == (
        "service_account",
        key,
    )
    assert service_account["gam_service_account_email"] == "sa@example.iam.gserviceaccount.com"

    mock_row = rows["t_mock"]
    assert mock_row["mock_manual_approval_required"] is True
    assert (mock_row["gam_network_currency"], mock_row["gam_secondary_currencies"]) == ("GBP", ["USD"])
    assert mock_row["config_json"] == {"test_behavior": {"fail_on_create": True}}

    kevel = rows["t_kevel"]
    assert (kevel["kevel_network_id"], kevel["kevel_api_key"]) == ("net-1", "plain-api-key")
    assert kevel["kevel_manual_approval_required"] is True
    assert kevel["config_json"] == {}

    triton = rows["t_triton"]
    assert (triton["triton_station_id"], triton["triton_api_key"]) == ("station-7", "plain-triton-key")
    assert triton["config_json"] == {}


#: Principals at the revision before, each mapping as stored, and the mapping the upgrade leaves.
#: A flat ``<short>_advertiser_id`` key is the form main's reader fell back to; the upgrade moves
#: it under the adapter's id, where every reader looks, unless that id already names the
#: advertiser main booked with. A nested advertiser that is empty or null names none:
#: main's GAM booking fell back to the flat key, so the flat key moves. An empty flat key named no
#: advertiser and goes.
_PRINCIPAL_MAPPINGS = {
    "p_flat_gam": ({"gam_advertiser_id": "123"}, {"google_ad_manager": {"advertiser_id": "123"}}),
    "p_both": (
        {"google_ad_manager": {"advertiser_id": "nested"}, "gam_advertiser_id": "flat"},
        {"google_ad_manager": {"advertiser_id": "nested"}},
    ),
    "p_empty_nested": (
        {"google_ad_manager": {"advertiser_id": "", "enabled": True}, "gam_advertiser_id": "12345"},
        {"google_ad_manager": {"advertiser_id": "12345", "enabled": True}},
    ),
    "p_null_nested": (
        {"google_ad_manager": {"advertiser_id": None}, "gam_advertiser_id": "678"},
        {"google_ad_manager": {"advertiser_id": "678"}},
    ),
    # GAM's booking read the nested advertiser_id alone, so a nested id or company_id beside the
    # flat key never booked: the flat key becomes the advertiser_id, and the alias stays as it was.
    "p_gam_company": (
        {"google_ad_manager": {"company_id": "456"}, "gam_advertiser_id": "123"},
        {"google_ad_manager": {"company_id": "456", "advertiser_id": "123"}},
    ),
    "p_gam_empty_company": (
        {"google_ad_manager": {"advertiser_id": "", "company_id": "456"}, "gam_advertiser_id": "123"},
        {"google_ad_manager": {"advertiser_id": "123", "company_id": "456"}},
    ),
    "p_gam_null_id": (
        {"google_ad_manager": {"advertiser_id": None, "id": "456"}, "gam_advertiser_id": "123"},
        {"google_ad_manager": {"advertiser_id": "123", "id": "456"}},
    ),
    "p_nested": ({"mock": {"advertiser_id": "m1"}}, {"mock": {"advertiser_id": "m1"}}),
    "p_removed_adapter": (
        {"kevel_advertiser_id": "k9", "mock_advertiser_id": ""},
        {"kevel": {"advertiser_id": "k9"}},
    ),
}


def _insert_principals(engine) -> None:
    with engine.begin() as conn:
        for principal_id, (stored, _folded) in _PRINCIPAL_MAPPINGS.items():
            conn.execute(
                text(
                    "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, "
                    "token_prefix) VALUES ('t_gam_oauth', :pid, :pid, CAST(:mappings AS jsonb), :pid, :prefix)"
                ),
                {"pid": principal_id, "prefix": principal_id[:16], "mappings": json.dumps(stored)},
            )


def _principal_mappings(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return dict(
            conn.execute(text("SELECT principal_id, platform_mappings FROM principals WHERE tenant_id = 't_gam_oauth'"))
            .tuples()
            .all()
        )


def test_the_upgrade_folds_flat_advertiser_keys_under_the_adapter_id_and_the_downgrade_keeps_them(at_previous):
    engine, db_url, _token, _key = at_previous
    _insert_principals(engine)

    run_alembic_upgrade(db_url, _REVISION)

    folded = {principal_id: expected for principal_id, (_stored, expected) in _PRINCIPAL_MAPPINGS.items()}
    assert {pid: m for pid, m in _principal_mappings(engine).items() if pid in folded} == folded

    # The nested form is what main's reader looks at first, so the downgrade leaves it.
    run_alembic_downgrade(db_url, _PREVIOUS)
    assert {pid: m for pid, m in _principal_mappings(engine).items() if pid in folded} == folded


def test_after_the_upgrade_each_principal_books_on_gam_with_the_advertiser_main_booked_with(at_previous):
    """Main's GAM booking took the nested ``advertiser_id``, else the flat ``gam_advertiser_id``."""
    engine, db_url, _token, _key = at_previous
    _insert_principals(engine)

    run_alembic_upgrade(db_url, _REVISION)

    booked_on_main = {
        "p_flat_gam": "123",
        "p_both": "nested",
        "p_empty_nested": "12345",
        "p_null_nested": "678",
        "p_gam_company": "123",
        "p_gam_empty_company": "123",
        "p_gam_null_id": "123",
    }
    rows = _principal_mappings(engine)
    assert {pid: resolve_advertiser_id(rows[pid], "google_ad_manager") for pid in booked_on_main} == booked_on_main


def test_the_upgrade_stops_on_a_record_naming_an_ad_server_it_cannot_place_and_changes_nothing(at_previous):
    engine, db_url, _token, _key = at_previous
    with engine.begin() as conn:
        seed_tenant(conn, "t_unplaced", ad_server=None)
        conn.execute(
            text("INSERT INTO adapter_config (tenant_id, adapter_type) VALUES ('t_unplaced', 'retired_ad_server')")
        )

    before = _documents(engine)

    with pytest.raises(RuntimeError) as stopped:
        run_alembic_upgrade(db_url, _REVISION)

    assert str(stopped.value) == (
        "adapter_config records name an ad server this revision cannot place: t_unplaced ('retired_ad_server'). "
        "Set each record's adapter_type to google_ad_manager or mock, then upgrade again."
    )
    columns = {column["name"] for column in inspect(engine).get_columns("adapter_config")}
    assert "gam_network_code" in columns, "the upgrade must stop before it drops a column"
    assert _documents(engine) == before, "the upgrade must stop before it writes a document"


#: The revision before fd7168df2175, which rewrites a stored ``gam`` to ``google_ad_manager``.
_BEFORE_CANONICAL_IDS = "889f77e96cb7"


def test_a_record_stored_as_gam_is_folded_as_a_google_ad_manager_record(migration_db):
    """A record main served under the alias ``gam`` reaches the fold as ``google_ad_manager`` and is folded as GAM's."""
    engine, db_url = reset_to_revision(
        migration_db,
        revision=_BEFORE_CANONICAL_IDS,
        tenant_id="t_gam_alias",
        tenant_name="GAM alias",
        subdomain="mig-gam-alias",
    )
    token = encrypt_api_key("alias-refresh-token")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, gam_network_code, gam_trafficker_id, "
                "gam_refresh_token, gam_auth_method) VALUES ('t_gam_alias', 'gam', '24680', '135', :token, 'oauth')"
            ),
            {"token": token},
        )

    run_alembic_upgrade(db_url, _REVISION)

    with engine.connect() as conn:
        adapter_type = conn.execute(
            text("SELECT adapter_type FROM adapter_config WHERE tenant_id = 't_gam_alias'")
        ).scalar_one()
    settings = gam.Settings.model_validate(_documents(engine)["t_gam_alias"])
    assert adapter_type == "google_ad_manager"
    assert (settings.network_code, settings.trafficker_id) == ("24680", "135")
    assert settings.auth is not None and settings.auth.method == "oauth"
    assert settings.auth.refresh_token.ciphertext == token, "the ciphertext is copied as it is"
