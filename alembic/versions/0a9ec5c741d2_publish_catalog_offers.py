"""Publish immutable seller offers with their explicit per-connection configurations.

Revision ID: 0a9ec5c741d2
Revises: cd97752b50a2
"""

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType
from src.core.database.product_version_ddl import DIRECT, PROFILE, install

revision = "0a9ec5c741d2"
down_revision = "cd97752b50a2"
branch_labels = None
depends_on = None


def _historical_memberships(bind) -> list[dict]:
    """The old primary key guarantees at most one configured owner per tenant."""
    documents = bind.execute(
        sa.text(
            """
        SELECT p.tenant_id, p.product_id, COALESCE(p.implementation_config, '{}'::jsonb) AS document,
            p.delivery_type, p.format_ids, p.format_options,
            CASE WHEN pr.id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                'targeted_ad_unit_ids', COALESCE(pr.inventory_config->'ad_units', '[]'::jsonb),
                'targeted_placement_ids', COALESCE(pr.inventory_config->'placements', '[]'::jsonb),
                'include_descendants', COALESCE(pr.inventory_config->'include_descendants', 'true'::jsonb)
            ) END || COALESCE(mappings.document, '{}'::jsonb) AS inherited
        FROM products p
        LEFT JOIN inventory_profiles pr ON pr.tenant_id = p.tenant_id AND pr.id = p.inventory_profile_id
        LEFT JOIN LATERAL (
          SELECT jsonb_object_agg(per_kind.key, per_kind.ids) AS document FROM (
            SELECT CASE m.inventory_type WHEN 'ad_unit' THEN 'targeted_ad_unit_ids' ELSE 'targeted_placement_ids' END AS key,
                   jsonb_agg(m.inventory_id ORDER BY m.id) AS ids
            FROM product_inventory_mappings m JOIN gam_inventory g ON g.tenant_id = m.tenant_id
                 AND g.inventory_type = m.inventory_type AND g.inventory_id = m.inventory_id
            WHERE m.tenant_id = p.tenant_id AND m.product_id = p.product_id AND m.inventory_type IN ('ad_unit','placement')
            GROUP BY m.inventory_type
          ) per_kind
        ) mappings ON TRUE
        ORDER BY p.tenant_id, p.product_id
        """
        )
    )
    from src.core.adapter_product import ProductAuthoringInputs, product_config_for

    adapter_keys = dict(bind.execute(sa.text("SELECT tenant_id, adapter_type FROM adapter_config")).all())
    memberships = []
    for tenant_id, product_id, document, delivery_type, format_ids, format_options, inherited in documents:
        if tenant_id not in adapter_keys:
            continue
        requires_review = not document.pop("auto_create_enabled", True)
        validated = product_config_for(
            adapter_keys[tenant_id],
            document,
            inherited=inherited,
            authoring=ProductAuthoringInputs(delivery_type, format_ids, format_options),
        )
        memberships.append(
            {
                "tenant_id": tenant_id,
                "product_id": product_id,
                "connection_id": tenant_id,
                "config_document": validated.model_dump(mode="json", by_alias=True),
                "requires_review": requires_review or validated.requires_booking_review,
            }
        )
    return memberships


def upgrade() -> None:
    bind = op.get_bind()
    op.execute(
        "LOCK TABLE adapter_config, products, pricing_options, inventory_profiles, "
        "product_publisher_selections, inventory_profile_publisher_selections, "
        "publisher_format_options, product_inventory_mappings, gam_inventory IN SHARE ROW EXCLUSIVE MODE"
    )
    memberships = _historical_memberships(bind)
    op.rename_table("adapter_config", "ad_server_connections")
    op.add_column("ad_server_connections", sa.Column("connection_id", sa.String(50), nullable=True))
    bind.execute(sa.text("UPDATE ad_server_connections SET connection_id = tenant_id"))
    op.alter_column("ad_server_connections", "connection_id", nullable=False)
    op.drop_constraint("adapter_config_pkey", "ad_server_connections", type_="primary")
    op.create_primary_key("ad_server_connections_pkey", "ad_server_connections", ["connection_id"])
    op.create_index("ix_ad_server_connections_tenant_id", "ad_server_connections", ["tenant_id"])
    op.create_unique_constraint("uq_connections_tenant_id", "ad_server_connections", ["tenant_id", "connection_id"])
    op.create_table(
        "product_connections",
        sa.Column("tenant_id", sa.String(50), nullable=False),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("connection_id", sa.String(50), nullable=False),
        sa.Column("config_document", JSONType(), nullable=False),
        sa.Column("requires_review", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("tenant_id", "product_id", "connection_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.product_id"],
            name="fk_product_connections_product",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["ad_server_connections.tenant_id", "ad_server_connections.connection_id"],
            name="fk_product_connections_connection",
            ondelete="CASCADE",
        ),
    )
    if memberships:
        bind.execute(
            sa.text(
                "INSERT INTO product_connections (tenant_id, product_id, connection_id, config_document, requires_review) "
                "VALUES (:tenant_id, :product_id, :connection_id, :config_document, :requires_review)"
            ).bindparams(sa.bindparam("config_document", type_=JSONType())),
            memberships,
        )
    op.create_table(
        "product_versions",
        sa.Column("version_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(50), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("terms", JSONType(), nullable=False),
        sa.UniqueConstraint("tenant_id", "product_id", "version_id", name="uq_published_product_version"),
    )
    op.add_column("products", sa.Column("published_version_id", sa.BigInteger()))
    op.create_foreign_key(
        "fk_product_published_version",
        "products",
        "product_versions",
        ["tenant_id", "product_id", "published_version_id"],
        ["tenant_id", "product_id", "version_id"],
    )
    install(op.execute)
    op.execute("SELECT publish_product_version(tenant_id,product_id) FROM products ORDER BY tenant_id,product_id")


def downgrade() -> None:
    op.execute("LOCK TABLE ad_server_connections IN ACCESS EXCLUSIVE MODE")
    op.execute("DROP TRIGGER immutable_offer ON product_versions")
    op.execute("DROP FUNCTION refuse_version_mutation()")
    for table in (*PROFILE, "publisher_format_options"):
        op.execute(f"DROP TRIGGER publish_offers ON {table}")
    for table in DIRECT:
        op.execute(f"DROP TRIGGER publish_offer ON {table}")
    op.execute("DROP FUNCTION publish_linked_offers()")
    op.execute("DROP FUNCTION publish_changed_product()")
    op.execute("DROP FUNCTION publish_product_version(text,text)")
    op.drop_constraint("fk_product_published_version", "products", type_="foreignkey")
    op.drop_column("products", "published_version_id")
    op.drop_table("product_versions")
    op.drop_table("product_connections")
    # Only the historical identity can be restored to the single-connection schema.
    op.execute("DELETE FROM ad_server_connections WHERE connection_id <> tenant_id")
    op.drop_constraint("uq_connections_tenant_id", "ad_server_connections", type_="unique")
    op.drop_index("ix_ad_server_connections_tenant_id", table_name="ad_server_connections")
    op.drop_constraint("ad_server_connections_pkey", "ad_server_connections", type_="primary")
    op.create_primary_key("adapter_config_pkey", "ad_server_connections", ["tenant_id"])
    op.drop_column("ad_server_connections", "connection_id")
    op.rename_table("ad_server_connections", "adapter_config")
