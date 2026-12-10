"""RFC2529 storage conversion preserves explicit IDs and refuses ambiguous sources.

Raw SQL seeds the predecessor schema, which the current ORM cannot represent.
"""

import json

import pytest
from sqlalchemy import inspect, text

from tests.integration.migration_helpers import reset_to_revision, run_alembic_downgrade, run_alembic_upgrade

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]
_MAIN = "cd97752b50a2"
_PREVIOUS = "0a9ec5c741d2"
_REVISION = "c82f6b9d1a40"


def _package_delete_rule(engine):
    return next(
        fk["options"].get("ondelete")
        for fk in inspect(engine).get_foreign_keys("media_packages")
        if fk["referred_table"] == "media_buys"
    )


def _package_sources(engine):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT package_id, xmin::text, package_config FROM media_packages ORDER BY package_id")
        ).all()


@pytest.fixture
def previous(migration_db):
    engine, url = reset_to_revision(
        migration_db,
        revision=_MAIN,
        tenant_id="connection-migration",
        tenant_name="Migration",
        subdomain="conn-mig",
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO adapter_config (tenant_id, adapter_type, config_json) "
                "VALUES ('connection-migration', 'google_ad_manager', '{\"network\": \"123\"}')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, token_prefix) "
                "VALUES ('connection-migration', 'p', 'Buyer', "
                "'{\"google_ad_manager\": {\"advertiser_id\": \"adv-live\"}}', 'hash', 'prefix')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media_buys (tenant_id, media_buy_id, principal_id, order_name, advertiser_name, "
                "start_date, end_date, status, raw_request) VALUES "
                "('connection-migration', 'seller-buy', 'p', 'Order', 'Buyer', '2026-01-01', '2026-02-01', "
                "'active', '{}')"
            )
        )
        for package_id, line in (("first", "line-1"), ("second", "line-2")):
            conn.execute(
                text(
                    "INSERT INTO media_packages (media_buy_id, package_id, package_config) "
                    "VALUES ('seller-buy', :pid, CAST(:config AS jsonb))"
                ),
                {
                    "pid": package_id,
                    "config": json.dumps({"platform_order_id": "order-live", "platform_line_item_id": line}),
                },
            )
    run_alembic_upgrade(url, _PREVIOUS)
    return engine, url


def test_upgrade_preserves_connection_and_live_identifiers_and_downgrade_restores_structure(previous):
    engine, url = previous
    run_alembic_upgrade(url, _REVISION)
    assert _package_delete_rule(engine) == "CASCADE"
    ownership = next(
        fk
        for fk in inspect(engine).get_foreign_keys("media_buy_placements")
        if fk["referred_table"] == "ad_server_connections"
    )
    assert ownership["options"]["deferrable"] is True
    assert ownership["options"]["initially"] == "DEFERRED"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT connection_id, tenant_id, config_json FROM ad_server_connections")).one() == (
            "connection-migration",
            "connection-migration",
            {"network": "123"},
        )
        assert conn.execute(
            text("SELECT media_buy_id, connection_id, order_id, advertiser_id FROM media_buy_placements")
        ).one() == ("seller-buy", "connection-migration", "order-live", "adv-live")
        assert conn.execute(
            text("SELECT package_id, line_item_ids FROM package_placements ORDER BY package_id")
        ).all() == [("first", ["line-1"]), ("second", ["line-2"])]
    run_alembic_downgrade(url, _PREVIOUS)
    assert _package_delete_rule(engine) is None
    assert "ad_server_connections" in inspect(engine).get_table_names()
    assert "package_placements" not in inspect(engine).get_table_names()


def test_preflight_reports_all_invalid_rows_without_rewriting_any_source(previous):
    engine, url = previous
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO principals (tenant_id, principal_id, name, platform_mappings, token_hash, token_prefix) "
                "SELECT tenant_id, 'p-valid', name, platform_mappings, 'hash-valid', 'prefix-valid' FROM principals"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media_buys (tenant_id, media_buy_id, principal_id, order_name, advertiser_name, "
                "start_date, end_date, status, raw_request) SELECT tenant_id, 'valid-buy', 'p-valid', order_name, "
                "advertiser_name, start_date, end_date, status, raw_request FROM media_buys"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media_packages (media_buy_id, package_id, package_config) "
                "VALUES ('valid-buy', 'valid-package', '{\"platform_order_id\": \"valid-order\"}')"
            )
        )
        conn.execute(
            text(
                "UPDATE media_packages SET package_config = jsonb_set(package_config::jsonb, '{platform_order_id}', "
                "'\"conflicting-order\"') WHERE package_id = 'second'"
            )
        )
        conn.execute(text("UPDATE principals SET platform_mappings = '{}' WHERE principal_id = 'p'"))
    before = _package_sources(engine)
    with pytest.raises(RuntimeError) as error:
        run_alembic_upgrade(url, _REVISION)
    assert "seller-buy" in str(error.value)
    assert "order" in str(error.value)
    assert "advertiser" in str(error.value)
    assert "valid-buy" not in str(error.value)
    assert "media_buy_placements" not in inspect(engine).get_table_names()
    assert _package_sources(engine) == before


@pytest.mark.parametrize("codepoint", [0, 0xD800], ids=["nul", "lone-surrogate"])
def test_preflight_rejects_json_identifiers_unrepresentable_in_text(previous, codepoint):
    engine, url = previous
    invalid_id = chr(codepoint)
    # The predecessor stores JSON, which accepts these escaped values. JSONB
    # operators would reject them during setup and never exercise preflight.
    with engine.begin() as conn:
        for package_id, line_id in (("first", "line-1"), ("second", "line-2")):
            conn.execute(
                text("UPDATE media_packages SET package_config = CAST(:document AS json) WHERE package_id = :pid"),
                {
                    "pid": package_id,
                    "document": json.dumps({"platform_order_id": invalid_id, "platform_line_item_id": line_id}),
                },
            )
    before = _package_sources(engine)
    assert all(row.package_config["platform_order_id"] == invalid_id for row in before)
    with pytest.raises(RuntimeError, match="invalid platform_order_id"):
        run_alembic_upgrade(url, _REVISION)
    assert "media_buy_placements" not in inspect(engine).get_table_names()
    assert _package_sources(engine) == before


@pytest.mark.parametrize("status", ["scheduled", "pending_approval"])
def test_missing_order_refuses_booked_but_accepts_unbooked_buys(previous, status):
    engine, url = previous
    with engine.begin() as conn:
        conn.execute(text("UPDATE media_buys SET status = :status, confirmed_at = NULL"), {"status": status})
        conn.execute(text("UPDATE media_packages SET package_config = '{}'"))
    if status == "scheduled":
        with pytest.raises(RuntimeError, match="seller-buy.*explicit order"):
            run_alembic_upgrade(url, _REVISION)
    else:
        run_alembic_upgrade(url, _REVISION)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM media_buy_placements")).scalar_one() == 0


def test_downgrade_discards_new_connections_without_choosing_a_replacement(previous):
    engine, url = previous
    run_alembic_upgrade(url, _REVISION)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ad_server_connections (connection_id, tenant_id, adapter_type) "
                "VALUES ('new-extra-connection', 'connection-migration', 'mock')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO tenants (tenant_id, name, subdomain, virtual_host, virtual_host_name, ad_server, is_active) "
                "VALUES ('new-only', 'New only', 'new-only', 'https://new-only.example.com', 'new-only.example.com', 'mock', true)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO ad_server_connections (connection_id, tenant_id, adapter_type) "
                "VALUES ('opaque-new-only', 'new-only', 'mock')"
            )
        )
    run_alembic_downgrade(url, _PREVIOUS)
    with engine.connect() as conn:
        assert set(conn.execute(text("SELECT connection_id FROM ad_server_connections")).scalars()) == {
            "connection-migration",
            "new-extra-connection",
            "opaque-new-only",
        }
    run_alembic_downgrade(url, _MAIN)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT tenant_id, adapter_type FROM adapter_config")).all() == [
            ("connection-migration", "google_ad_manager")
        ]


def test_multiple_connections_require_explicit_ownership_for_every_mapped_package(previous):
    engine, url = previous
    with engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO ad_server_connections (tenant_id, connection_id, adapter_type)
            VALUES ('connection-migration','additional','google_ad_manager')
        """)
        )
        conn.execute(
            text("""
            UPDATE media_packages SET package_config=package_config::jsonb || '{"connection_id":"additional"}'
            WHERE package_id='first'
        """)
        )
    before = _package_sources(engine)
    with pytest.raises(RuntimeError, match="seller-buy.*ambiguous owning connection"):
        run_alembic_upgrade(url, _REVISION)
    assert _package_sources(engine) == before
    assert "media_buy_placements" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(
            text("""
            UPDATE media_packages SET package_config=package_config::jsonb || '{"connection_id":"additional"}'
            WHERE package_id='second'
        """)
        )
    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT connection_id, order_id FROM media_buy_placements")).one() == (
            "additional",
            "order-live",
        )
        assert conn.execute(text("SELECT DISTINCT connection_id FROM package_placements")).scalars().all() == [
            "additional"
        ]


def test_order_only_legacy_packages_preserve_connection_membership(previous):
    engine, url = previous
    with engine.begin() as conn:
        conn.execute(text('UPDATE media_packages SET package_config = \'{"platform_order_id": "mock-order"}\''))
        conn.execute(text("UPDATE ad_server_connections SET adapter_type = 'mock'"))
        conn.execute(
            text('UPDATE principals SET platform_mappings = \'{"mock": {"advertiser_id": "mock-advertiser"}}\'')
        )
        assert conn.execute(text("SELECT account_id FROM media_buys")).scalar_one() is None
    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT advertiser_id FROM media_buy_placements")).scalar_one() == "mock-advertiser"
        assert conn.execute(
            text("SELECT package_id, line_item_ids FROM package_placements ORDER BY package_id")
        ).all() == [("first", []), ("second", [])]


@pytest.mark.parametrize("adapter_type", ["triton", "triton_digital"])
@pytest.mark.parametrize(
    "mappings",
    [{"triton": {"advertiser_id": "triton-live"}}, {"triton_advertiser_id": "triton-live"}],
    ids=["nested", "flat"],
)
def test_historical_triton_alias_preserves_explicit_live_identifiers(previous, adapter_type, mappings):
    engine, url = previous
    with engine.begin() as conn:
        conn.execute(text("UPDATE ad_server_connections SET adapter_type = :adapter"), {"adapter": adapter_type})
        conn.execute(
            text("UPDATE principals SET platform_mappings = CAST(:mappings AS json)"),
            {"mappings": json.dumps(mappings)},
        )
    before = _package_sources(engine)
    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT adapter_type FROM ad_server_connections")).scalar_one() == adapter_type
        assert conn.execute(text("SELECT order_id, advertiser_id FROM media_buy_placements")).one() == (
            "order-live",
            "triton-live",
        )
        assert conn.execute(
            text("SELECT package_id, line_item_ids FROM package_placements ORDER BY package_id")
        ).all() == [("first", ["line-1"]), ("second", ["line-2"])]
    assert _package_sources(engine) == before


def _historical_selected_account(previous, *, adapter_type, sandbox, mappings):
    engine, url = previous
    account_id = "actual-selected-account"
    with engine.begin() as conn:
        conn.execute(text("UPDATE ad_server_connections SET adapter_type = :adapter"), {"adapter": adapter_type})
        conn.execute(
            text("UPDATE principals SET platform_mappings = CAST(:mappings AS json)"),
            {"mappings": json.dumps(mappings)},
        )
        conn.execute(
            text(
                "INSERT INTO accounts (tenant_id, account_id, name, status, sandbox, platform_mappings) "
                "VALUES ('connection-migration', :account, 'Selected account', 'active', :sandbox, '{}')"
            ),
            {"account": account_id, "sandbox": sandbox},
        )
        conn.execute(text("UPDATE media_buys SET account_id = :account"), {"account": account_id})
        conn.execute(
            text("UPDATE media_packages SET package_config = CAST(:document AS json)"),
            {"document": json.dumps({"platform_order_id": "mock-order"})},
        )
    return engine, url, account_id


def _assert_selected_simulation_binding(previous, *, adapter_type, sandbox, mappings):
    engine, url, account_id = _historical_selected_account(
        previous, adapter_type=adapter_type, sandbox=sandbox, mappings=mappings
    )
    before = _package_sources(engine)
    run_alembic_upgrade(url, _REVISION)
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT tenant_id, connection_id, order_id, advertiser_id FROM media_buy_placements")
        ).one() == ("connection-migration", "connection-migration", "mock-order", account_id)
        assert conn.execute(
            text("SELECT package_id, line_item_ids FROM package_placements ORDER BY package_id")
        ).all() == [("first", []), ("second", [])]
    assert _package_sources(engine) == before


@pytest.mark.parametrize("adapter_type", ["triton", "triton_digital"])
def test_historical_sandbox_uses_selected_account_reference_without_live_mapping(previous, adapter_type):
    _assert_selected_simulation_binding(
        previous, adapter_type=adapter_type, sandbox=True, mappings={"mock": {"advertiser_id": "mock-only"}}
    )


def test_historical_configured_mock_uses_selected_production_account_without_vendor_mapping(previous):
    _assert_selected_simulation_binding(
        previous,
        adapter_type="mock",
        sandbox=False,
        mappings={"google_ad_manager": {"advertiser_id": "another-vendor"}},
    )


def test_historical_live_missing_binding_cannot_use_the_account_reference(previous):
    engine, url, _account_id = _historical_selected_account(
        previous, adapter_type="triton", sandbox=False, mappings={"mock": {"advertiser_id": "mock-only"}}
    )
    before = _package_sources(engine)
    with pytest.raises(RuntimeError, match="missing or invalid advertiser"):
        run_alembic_upgrade(url, _REVISION)
    assert "media_buy_placements" not in inspect(engine).get_table_names()
    assert _package_sources(engine) == before
