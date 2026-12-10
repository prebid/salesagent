"""Bind historical products only to their persisted original connection.

Revision ID: be7d110cbee6
Revises: 578f77e0aae3

This checkpoint adds membership, not another editable configuration document.
Every source is preflighted under locks before DDL/writes. Downgrade drops the
membership structure; it preserves catalog/configuration and booked history,
but cannot restore membership choices made after this upgrade.
"""

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

revision: str = "be7d110cbee6"
down_revision: str | None = "578f77e0aae3"
branch_labels: str | None = None
depends_on: str | None = None


def _historical_memberships(bind) -> list[dict]:
    # Full preflight deliberately retains the source keys/errors in memory. For a
    # catalog too large for this, stream into a temporary validation plan before
    # any persistent DDL/write, never interleave validation with conversion.
    products = bind.execute(sa.text("SELECT tenant_id, product_id FROM products ORDER BY tenant_id, product_id")).all()
    catalog = set(products)
    originals = dict(
        bind.execute(
            sa.text(
                "SELECT tenant_id, connection_id FROM ad_server_connections "
                "WHERE connection_id = tenant_id ORDER BY tenant_id"
            )
        ).all()
    )
    errors = []
    placed = bind.execute(
        sa.text(
            "SELECT buy.tenant_id, package.media_buy_id, package.package_id, placed.connection_id, "
            "package.package_config FROM package_placements AS placed "
            "JOIN media_buy_placements AS placement ON placement.media_buy_id = placed.media_buy_id "
            "AND placement.connection_id = placed.connection_id "
            "JOIN media_buys AS buy ON buy.media_buy_id = placement.media_buy_id "
            "AND buy.tenant_id = placement.tenant_id "
            "JOIN media_packages AS package ON package.media_buy_id = placed.media_buy_id "
            "AND package.package_id = placed.package_id "
            "ORDER BY buy.tenant_id, package.media_buy_id, package.package_id, placed.connection_id"
        )
    ).all()
    for tenant_id, buy_id, package_id, connection_id, config in placed:
        location = f"tenant {tenant_id}, buy {buy_id}, package {package_id}, connection {connection_id}"
        product_id = config.get("product_id") if isinstance(config, dict) else None
        if not isinstance(product_id, str) or not product_id.strip():
            errors.append(f"{location}: missing or malformed explicit product attribution")
        elif (tenant_id, product_id) not in catalog:
            # A product removed from today's catalog still has valid booked history.
            continue
        elif originals.get(tenant_id) != connection_id:
            errors.append(f"{location}: product {product_id} conflicts with its original connection")

    bare_orders = bind.execute(
        sa.text(
            "SELECT buy.tenant_id, placement.media_buy_id, placement.connection_id "
            "FROM media_buy_placements AS placement "
            "JOIN media_buys AS buy ON buy.media_buy_id = placement.media_buy_id "
            "AND buy.tenant_id = placement.tenant_id "
            "WHERE NOT EXISTS (SELECT 1 FROM package_placements AS placed "
            "WHERE placed.media_buy_id = placement.media_buy_id "
            "AND placed.connection_id = placement.connection_id) "
            "ORDER BY buy.tenant_id, placement.media_buy_id, placement.connection_id"
        )
    ).all()
    for tenant_id, buy_id, connection_id in bare_orders:
        errors.append(
            f"tenant {tenant_id}, buy {buy_id}, connection {connection_id}: "
            "bare order has no explicit package attribution"
        )
    if errors:
        raise RuntimeError("Product connection preflight failed:\n" + "\n".join(errors))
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

    adapter_keys = dict(bind.execute(sa.text("SELECT connection_id, adapter_type FROM ad_server_connections")).all())
    memberships = []
    for tenant_id, product_id, document, delivery_type, format_ids, format_options, inherited in documents:
        if tenant_id not in originals:
            continue
        owner = originals[tenant_id]
        requires_review = not document.pop("auto_create_enabled", True)
        validated = product_config_for(
            adapter_keys[owner],
            document,
            inherited=inherited,
            authoring=ProductAuthoringInputs(delivery_type, format_ids, format_options),
        )
        memberships.append(
            {
                "tenant_id": tenant_id,
                "product_id": product_id,
                "connection_id": owner,
                "config_document": validated.model_dump(mode="json", by_alias=True),
                "requires_review": requires_review or validated.requires_booking_review,
            }
        )
    return memberships


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "LOCK TABLE products, ad_server_connections, media_buys, media_packages, "
            "media_buy_placements, package_placements IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    memberships = _historical_memberships(bind)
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


def downgrade() -> None:
    # Membership is intentionally lossy; none of its parent/history rows is rewritten.
    op.drop_table("product_connections")
