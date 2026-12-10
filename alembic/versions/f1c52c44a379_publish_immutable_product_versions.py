"""Bind every accepted package to the evidenced version of its purchased offer.

Revision ID: f1c52c44a379
Revises: 578f77e0aae3
"""

import json
from pathlib import Path

import sqlalchemy as sa

from alembic import context, op
from src.core.database.json_type import JSONType
from src.core.database.product_version_ddl import install_bookings
from src.core.database.product_version_preflight import historical_bindings

revision = "f1c52c44a379"
down_revision = "578f77e0aae3"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "LOCK TABLE media_packages, media_buys, products, pricing_options, product_connections, "
            "inventory_profiles, product_publisher_selections, inventory_profile_publisher_selections, "
            "publisher_format_options, ad_server_connections, media_buy_placements, package_placements IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    path = context.get_x_argument(as_dictionary=True).get("booked_product_evidence")
    evidence = json.loads(Path(path).read_text()) if path else []
    historical = historical_bindings(bind, evidence)
    op.add_column("media_packages", sa.Column("booked_version_id", sa.BigInteger()))
    op.create_foreign_key(
        "fk_package_booked_version",
        "media_packages",
        "product_versions",
        ["booked_version_id"],
        ["version_id"],
        ondelete="RESTRICT",
    )
    install_bookings(op.execute)
    for item in historical:
        product_id = item.terms.product["product_id"]
        terms = item.terms.model_dump(mode="json")
        insert = sa.text("""
            WITH held AS (SELECT version_id FROM product_versions
                          WHERE tenant_id=:tenant AND product_id=:pid AND terms=:terms LIMIT 1),
                 added AS (INSERT INTO product_versions(tenant_id,product_id,terms)
                           SELECT :tenant,:pid,:terms WHERE NOT EXISTS (SELECT FROM held) RETURNING version_id)
            UPDATE media_packages SET booked_version_id=(SELECT version_id FROM held UNION ALL SELECT version_id FROM added)
            WHERE media_buy_id=:buy AND package_id=:package
        """).bindparams(sa.bindparam("terms", type_=JSONType()))
        bind.execute(
            insert,
            dict(tenant=item.tenant_id, pid=product_id, terms=terms, buy=item.media_buy_id, package=item.package_id),
        )
    op.alter_column("media_packages", "booked_version_id", nullable=False)


def downgrade():
    op.execute("DROP TRIGGER preserve_buy_tenant ON media_buys")
    op.execute("DROP FUNCTION preserve_buy_tenant()")
    op.execute("DROP TRIGGER validate_booked_offer ON media_packages")
    op.execute("DROP FUNCTION check_package_version()")
    op.drop_constraint("fk_package_booked_version", "media_packages", type_="foreignkey")
    op.drop_column("media_packages", "booked_version_id")
