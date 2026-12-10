"""Preserve explicit legacy connection/order mappings (RFC2529 §§3,6).

Revision ID: c82f6b9d1a40
Revises: cd97752b50a2
All source rows are checked before DDL or data writes. Adapter-specific typed
document conversion belongs to that adapter's migration, not this revision.
Legacy JSON keys remain historical inputs until final cleanup; runtime mapping
reads and writes use only the placement tables.
"""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

# revision identifiers, used by Alembic.
revision: str = "c82f6b9d1a40"
down_revision: str | Sequence[str] | None = "cd97752b50a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _identifier(value: Any) -> str | None:
    # Historical JSON sometimes contains numeric vendor IDs. A boolean,
    # container or whitespace-only string is never a vendor identifier.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    result = str(value)
    # Legacy JSON accepts escaped NUL and lone surrogates, while the target
    # PostgreSQL UTF-8 text columns do not. Refuse them before any DDL/writes.
    if "\x00" in result:
        return None
    try:
        result.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return result if result.strip() and len(result) <= 100 else None


def _advertiser(mappings: Any, adapter: str) -> str | None:
    if not isinstance(mappings, dict):
        return None
    # Freeze the aliases supported by this historical conversion, independent
    # of future adapter registrations and configuration document versions.
    key = {"gam": "google_ad_manager", "triton_digital": "triton"}.get(adapter, adapter)
    nested = mappings.get(key)
    if isinstance(nested, dict):
        for field in ("advertiser_id", "id", "company_id"):
            if field in nested:
                return _identifier(nested[field])
    old_key = "gam" if key == "google_ad_manager" else key
    return _identifier(mappings.get(f"{old_key}_advertiser_id"))


def _preflight(bind: sa.Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    problems: list[str] = []
    configs = {row.tenant_id: row for row in bind.execute(sa.text("SELECT * FROM adapter_config"))}
    for tenant, row in configs.items():
        if not isinstance(row.adapter_type, str) or not row.adapter_type.strip():
            problems.append(f"connection {tenant}: missing adapter_type")
        if not isinstance(row.config_json, dict):
            problems.append(f"connection {tenant}: config_json must be an object")
    packages: dict[str, list[Any]] = defaultdict(list)
    for row in bind.execute(sa.text("SELECT media_buy_id, package_id, package_config FROM media_packages")):
        packages[row.media_buy_id].append(row)
        if not isinstance(row.package_config, dict):
            problems.append(f"package {row.media_buy_id}/{row.package_id}: package_config must be an object")
    buys: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    for buy in bind.execute(
        sa.text(
            "SELECT b.media_buy_id, b.tenant_id, b.status, b.confirmed_at, a.account_id, "
            "a.sandbox, p.platform_mappings "
            "FROM media_buys b LEFT JOIN principals p "
            "ON p.tenant_id = b.tenant_id AND p.principal_id = b.principal_id "
            "LEFT JOIN accounts a ON a.tenant_id = b.tenant_id AND a.account_id = b.account_id"
        )
    ):
        order_ids: set[str] = set()
        mapped_lines: list[tuple[str, list[str]]] = []
        for package in packages[buy.media_buy_id]:
            document = package.package_config
            if not isinstance(document, dict):
                continue
            for key in ("platform_order_id", "platform_line_item_id"):
                if key in document and document[key] is not None and _identifier(document[key]) is None:
                    problems.append(f"package {buy.media_buy_id}/{package.package_id}: invalid {key}")
            order_id = _identifier(document.get("platform_order_id"))
            line_id = _identifier(document.get("platform_line_item_id"))
            if order_id is not None:
                order_ids.add(order_id)
                mapped_lines.append((package.package_id, [line_id] if line_id is not None else []))
            if line_id is not None:
                if order_id is None:
                    problems.append(f"package {buy.media_buy_id}/{package.package_id}: line item without order ID")
        live = buy.confirmed_at is not None or buy.status in {
            "active",
            "approved",
            "ready",
            "scheduled",
            "pending_activation",
            "paused",
            "pending_start",
            "completed",
            "canceled",
        }
        if not order_ids and not mapped_lines and not live:
            continue
        if len(order_ids) != 1:
            problems.append(f"buy {buy.media_buy_id}: expected one explicit order ID, found {sorted(order_ids)}")
        config = configs.get(buy.tenant_id)
        if config is None:
            problems.append(f"buy {buy.media_buy_id}: missing owning connection for tenant {buy.tenant_id}")
            continue
        # Both configured Mock and sandbox-selected simulation belong to the
        # actual selected account. Older account-less rows keep their explicit
        # historical mapping; no account or live vendor identifier is invented.
        advertiser_id = (
            _identifier(buy.account_id)
            if (buy.sandbox or config.adapter_type == "mock") and buy.account_id is not None
            else _advertiser(buy.platform_mappings, config.adapter_type)
        )
        if advertiser_id is None:
            problems.append(f"buy {buy.media_buy_id}: missing or invalid advertiser ID")
        if len(order_ids) == 1 and advertiser_id is not None:
            buys.append(
                {
                    "tenant_id": buy.tenant_id,
                    "connection_id": buy.tenant_id,
                    "media_buy_id": buy.media_buy_id,
                    "order_id": next(iter(order_ids)),
                    "advertiser_id": advertiser_id,
                }
            )
            lines.extend(
                {
                    "media_buy_id": buy.media_buy_id,
                    "connection_id": buy.tenant_id,
                    "package_id": package_id,
                    "line_item_ids": line_ids,
                }
                for package_id, line_ids in mapped_lines
            )
    if problems:
        raise RuntimeError("Connection/placement preflight failed:\n" + "\n".join(problems))
    return buys, lines


def upgrade() -> None:
    bind = op.get_bind()
    # Keep the preflight source stable through conversion. Locking does not
    # write rows: invalid source leaves the schema and every xmin unchanged.
    bind.execute(
        sa.text(
            "LOCK TABLE adapter_config, media_buys, media_packages, principals, accounts IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    buys, lines = _preflight(bind)
    op.add_column(
        "media_buys", sa.Column("initial_booking_failed", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    # Match the existing ORM delete-orphan relationship in bulk/tenant deletes too.
    op.drop_constraint("media_packages_media_buy_id_fkey", "media_packages", type_="foreignkey")
    op.create_foreign_key(
        "media_packages_media_buy_id_fkey",
        "media_packages",
        "media_buys",
        ["media_buy_id"],
        ["media_buy_id"],
        ondelete="CASCADE",
    )
    op.rename_table("adapter_config", "ad_server_connections")
    op.add_column(
        "ad_server_connections",
        sa.Column("requires_booking_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    bind.execute(
        sa.text("""
      UPDATE ad_server_connections SET requires_booking_review = COALESCE(CASE adapter_type
        WHEN 'google_ad_manager' THEN gam_manual_approval_required WHEN 'gam' THEN gam_manual_approval_required
        WHEN 'kevel' THEN kevel_manual_approval_required WHEN 'mock' THEN mock_manual_approval_required
        ELSE FALSE END, FALSE)
    """)
    )
    for name in ("gam", "kevel", "mock"):
        op.drop_column("ad_server_connections", f"{name}_manual_approval_required")
    op.add_column("ad_server_connections", sa.Column("connection_id", sa.String(50), nullable=True))
    bind.execute(sa.text("UPDATE ad_server_connections SET connection_id = tenant_id"))
    op.alter_column("ad_server_connections", "connection_id", nullable=False)
    op.drop_constraint("adapter_config_pkey", "ad_server_connections", type_="primary")
    op.create_primary_key("ad_server_connections_pkey", "ad_server_connections", ["connection_id"])
    op.create_index("ix_ad_server_connections_tenant_id", "ad_server_connections", ["tenant_id"])
    op.create_unique_constraint("uq_connections_tenant_id", "ad_server_connections", ["tenant_id", "connection_id"])
    op.create_unique_constraint("uq_media_buys_tenant_id", "media_buys", ["tenant_id", "media_buy_id"])
    op.create_table(
        "media_buy_placements",
        sa.Column("media_buy_id", sa.String(100), primary_key=True),
        sa.Column("connection_id", sa.String(50), primary_key=True),
        sa.Column("tenant_id", sa.String(50), nullable=False),
        sa.Column("advertiser_id", sa.String(100), nullable=False),
        sa.Column("order_id", sa.String(100), nullable=False),
        sa.Column("line_item_creative_sizes", JSONType, nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "media_buy_id"], ["media_buys.tenant_id", "media_buys.media_buy_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["ad_server_connections.tenant_id", "ad_server_connections.connection_id"],
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("idx_media_buy_placements_tenant", "media_buy_placements", ["tenant_id"])
    op.create_table(
        "package_placements",
        sa.Column("media_buy_id", sa.String(100), primary_key=True),
        sa.Column("package_id", sa.String(100), primary_key=True),
        sa.Column("connection_id", sa.String(50), primary_key=True),
        sa.Column("line_item_ids", JSONType, nullable=False),
        sa.Column("held_associations", JSONType, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.ForeignKeyConstraint(
            ["media_buy_id", "connection_id"],
            ["media_buy_placements.media_buy_id", "media_buy_placements.connection_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["media_buy_id", "package_id"],
            ["media_packages.media_buy_id", "media_packages.package_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(line_item_ids) = 'array'",
            name="ck_placement_line_items_array",
        ),
    )
    for table, rows in (("media_buy_placements", buys), ("package_placements", lines)):
        if rows:
            op.bulk_insert(sa.Table(table, sa.MetaData(), autoload_with=bind), rows)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("LOCK TABLE ad_server_connections IN SHARE ROW EXCLUSIVE MODE"))
    # The old schema cannot express additional/new connections or their mappings.
    # Retain only the known original row assigned by upgrade, never an arbitrary
    # first row. Tenants created after upgrade may therefore have no legacy row.
    # Original historical package JSON is untouched through the round trip.
    op.drop_table("package_placements")
    op.drop_index("idx_media_buy_placements_tenant", table_name="media_buy_placements")
    op.drop_table("media_buy_placements")
    op.drop_constraint("media_packages_media_buy_id_fkey", "media_packages", type_="foreignkey")
    op.create_foreign_key(
        "media_packages_media_buy_id_fkey", "media_packages", "media_buys", ["media_buy_id"], ["media_buy_id"]
    )
    bind.execute(sa.text("DELETE FROM ad_server_connections WHERE connection_id <> tenant_id"))
    op.drop_column("media_buys", "initial_booking_failed")
    op.drop_constraint("uq_media_buys_tenant_id", "media_buys", type_="unique")
    op.drop_constraint("uq_connections_tenant_id", "ad_server_connections", type_="unique")
    op.drop_index("ix_ad_server_connections_tenant_id", table_name="ad_server_connections")
    op.drop_constraint("ad_server_connections_pkey", "ad_server_connections", type_="primary")
    op.create_primary_key("adapter_config_pkey", "ad_server_connections", ["tenant_id"])
    op.drop_column("ad_server_connections", "connection_id")
    for name in ("gam", "kevel", "mock"):
        op.add_column("ad_server_connections", sa.Column(f"{name}_manual_approval_required", sa.Boolean()))
    bind.execute(
        sa.text("""
      UPDATE ad_server_connections SET
        gam_manual_approval_required = requires_booking_review AND adapter_type IN ('google_ad_manager','gam'),
        kevel_manual_approval_required = requires_booking_review AND adapter_type = 'kevel',
        mock_manual_approval_required = requires_booking_review AND adapter_type = 'mock'
    """)
    )
    op.drop_column("ad_server_connections", "requires_booking_review")
    op.rename_table("ad_server_connections", "adapter_config")
