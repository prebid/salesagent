"""ad server connections, one per product

Revision ID: 1b1010d59e6d
Revises: cd97752b50a2
Create Date: 2026-12-10 19:26:10.354841

RFC #2529 §3 "Connections and placements", step 1 of its connection work (#2890). A tenant
has ad-server connections, each product names exactly one, and the connection is the only
store of the adapter type.

- ``adapter_config`` becomes ``ad_server_connections``, keyed by ``connection_id``.
  ``tenant_id`` stays a foreign key to ``tenants`` and stays unique until #2892 keys the GAM
  catalog tables by connection; until then a second GAM connection would share the first
  one's tenant-keyed inventory, orders and sync jobs.
- ``products.connection_id`` is required, with a foreign key on ``(tenant_id,
  connection_id)``, so the database refuses a product naming another tenant's connection.
  Every existing product takes its tenant's connection.
- ``tenants.ad_server``, the second store of the adapter type, is dropped. A tenant whose
  ``ad_server`` names an adapter it has no ``adapter_config`` row for gets a connection of
  that adapter first, since that is the operator's recorded choice. A tenant with neither
  has chosen no ad server and keeps zero connections.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1b1010d59e6d"
down_revision: str | Sequence[str] | None = "cd97752b50a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The registry's aliases as this revision ran: ``gam`` and ``google_ad_manager`` name one
#: adapter, as do ``triton`` and ``triton_digital``. Inlined, not imported from
#: ``src.adapters``: a revision keeps the rules it ran under.
_ALIASES = {"gam": "google_ad_manager", "triton_digital": "triton"}


def _same_adapter(a: str, b: str) -> bool:
    return _ALIASES.get(a, a) == _ALIASES.get(b, b)


def _refuse_unconvertible_tenants() -> None:
    """Stop before any write when a tenant cannot be given its connections faithfully.

    RFC #2529 §6: "A row that cannot be converted stops the migration before it writes
    anything, with the list of rows and reasons." A tenant with products but neither an
    ``adapter_config`` row nor an ``ad_server`` chose no ad server for them to book on, and
    giving them the mock would make a fallback permanent. A disagreeing ``ad_server`` cannot
    be resolved either: guessing which store is right would move that tenant's products to
    an ad server its operator may not have meant.
    """
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT t.tenant_id, t.ad_server, a.adapter_type, "
                "EXISTS (SELECT 1 FROM products p WHERE p.tenant_id = t.tenant_id) AS has_products "
                "FROM tenants t LEFT JOIN adapter_config a ON a.tenant_id = t.tenant_id "
                "ORDER BY t.tenant_id"
            )
        )
        .fetchall()
    )
    problems = []
    for tenant_id, ad_server, adapter_type, has_products in rows:
        if adapter_type is None:
            if has_products and not ad_server:
                problems.append(f"  {tenant_id!r} has products but names no ad server for them to book on")
        elif ad_server and not _same_adapter(ad_server, adapter_type):
            problems.append(
                f"  {tenant_id!r} says ad_server={ad_server!r} but its adapter_config says adapter_type={adapter_type!r}"
            )
    if problems:
        raise RuntimeError(
            f"{len(problems)} tenant(s) cannot be given an ad-server connection:\n"
            + "\n".join(problems)
            + "\nThe connection becomes the only store of a tenant's adapter type, so a tenant with "
            "products needs an adapter_config row or a tenants.ad_server naming its adapter, and "
            "tenants.ad_server must name the same adapter as the row or be empty. Fix each row, then "
            "re-run the migration."
        )


def upgrade() -> None:
    """Rename the table, key it by connection, point every product at its connection, drop ad_server."""
    _refuse_unconvertible_tenants()
    op.execute(
        "INSERT INTO adapter_config (tenant_id, adapter_type) "
        "SELECT t.tenant_id, t.ad_server FROM tenants t "
        "WHERE t.ad_server IS NOT NULL AND t.ad_server <> '' "
        "AND NOT EXISTS (SELECT 1 FROM adapter_config a WHERE a.tenant_id = t.tenant_id)"
    )
    inspector = sa.inspect(op.get_bind())
    old_pk = inspector.get_pk_constraint("adapter_config")["name"]

    op.rename_table("adapter_config", "ad_server_connections")
    op.execute("ALTER INDEX idx_adapter_config_type RENAME TO idx_ad_server_connections_type")

    op.add_column("ad_server_connections", sa.Column("connection_id", sa.String(100), nullable=True))
    op.execute("UPDATE ad_server_connections SET connection_id = gen_random_uuid()::text")
    op.alter_column("ad_server_connections", "connection_id", nullable=False)
    op.drop_constraint(old_pk, "ad_server_connections", type_="primary")
    op.create_primary_key("ad_server_connections_pkey", "ad_server_connections", ["connection_id"])
    op.create_unique_constraint("uq_ad_server_connections_tenant", "ad_server_connections", ["tenant_id"])
    op.create_unique_constraint(
        "uq_ad_server_connections_tenant_connection", "ad_server_connections", ["tenant_id", "connection_id"]
    )

    op.add_column("products", sa.Column("connection_id", sa.String(100), nullable=True))
    op.execute(
        "UPDATE products p SET connection_id = c.connection_id "
        "FROM ad_server_connections c WHERE c.tenant_id = p.tenant_id"
    )
    op.alter_column("products", "connection_id", nullable=False)
    op.create_foreign_key(
        "fk_products_connection",
        "products",
        "ad_server_connections",
        ["tenant_id", "connection_id"],
        ["tenant_id", "connection_id"],
    )
    op.create_index("idx_products_connection", "products", ["tenant_id", "connection_id"])

    op.drop_column("tenants", "ad_server")


def downgrade() -> None:
    """Restore ``tenants.ad_server`` from the connection, and the tenant-keyed ``adapter_config``.

    Exact while every tenant has one connection, which the unique ``tenant_id`` guarantees.
    """
    op.add_column("tenants", sa.Column("ad_server", sa.String(50), nullable=True))
    op.execute(
        "UPDATE tenants t SET ad_server = c.adapter_type FROM ad_server_connections c WHERE c.tenant_id = t.tenant_id"
    )

    op.drop_index("idx_products_connection", table_name="products")
    op.drop_constraint("fk_products_connection", "products", type_="foreignkey")
    op.drop_column("products", "connection_id")

    op.drop_constraint("uq_ad_server_connections_tenant_connection", "ad_server_connections", type_="unique")
    op.drop_constraint("uq_ad_server_connections_tenant", "ad_server_connections", type_="unique")
    op.drop_constraint("ad_server_connections_pkey", "ad_server_connections", type_="primary")
    op.drop_column("ad_server_connections", "connection_id")
    op.create_primary_key("adapter_config_pkey", "ad_server_connections", ["tenant_id"])

    op.execute("ALTER INDEX idx_ad_server_connections_type RENAME TO idx_adapter_config_type")
    op.rename_table("ad_server_connections", "adapter_config")
