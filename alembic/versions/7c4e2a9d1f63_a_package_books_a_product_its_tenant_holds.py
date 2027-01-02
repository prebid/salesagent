"""a package books a product its tenant holds, and a booked product cannot be deleted

Revision ID: 7c4e2a9d1f63
Revises: 3cbc20ff3d72
Create Date: 2026-12-29

A buy reaches its ad server through the products its packages book (#2523). An operator who
deleted such a product left the buy reaching no ad server: an update refused, delivery read as
zero, a creative hold that never reached the line item (#2964). Every package now names its
buy's tenant, and the product it books (``package_config ->> 'product_id'``, computed by the
database) is a foreign key into ``products`` with ON DELETE RESTRICT, so a product any package
books cannot be deleted. A package can't sit on another tenant than its buy: the key it names
its buy by is ``(media_buy_id, tenant_id)``.

The upgrade refuses to run, and changes nothing, while the data breaks the rule: a package
whose product its tenant doesn't hold, or a buy that holds no package. Each refusal names the
count; docs/deployment/single-tenant.md "Checks before an upgrade" lists the rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c4e2a9d1f63"
down_revision: str | Sequence[str] | None = "3cbc20ff3d72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BUY_KEY = "uq_media_buys_media_buy_tenant"
_BUY_FK = "fk_media_packages_media_buy"
_PRODUCT_FK = "fk_media_packages_product"
_PRODUCT_INDEX = "idx_media_packages_product"


def _refuse_unheld_data() -> None:
    bind = op.get_bind()
    unheld = bind.execute(
        sa.text(
            "SELECT count(*) FROM media_packages mp JOIN media_buys mb ON mb.media_buy_id = mp.media_buy_id "
            "WHERE NOT EXISTS (SELECT 1 FROM products p WHERE p.tenant_id = mb.tenant_id "
            "AND p.product_id = mp.package_config ->> 'product_id')"
        )
    ).scalar()
    if unheld:
        raise RuntimeError(
            f"{unheld} media packages book no product their tenant holds; "
            "restore each product under its product_id, or delete the package"
        )
    empty = bind.execute(
        sa.text(
            "SELECT count(*) FROM media_buys mb "
            "WHERE NOT EXISTS (SELECT 1 FROM media_packages mp WHERE mp.media_buy_id = mb.media_buy_id)"
        )
    ).scalar()
    if empty:
        raise RuntimeError(f"{empty} media buys hold no package; add each its package rows, or delete the buy")


def upgrade() -> None:
    _refuse_unheld_data()
    op.add_column("media_packages", sa.Column("tenant_id", sa.String(50), nullable=True))
    op.execute(
        "UPDATE media_packages mp SET tenant_id = mb.tenant_id "
        "FROM media_buys mb WHERE mb.media_buy_id = mp.media_buy_id"
    )
    op.alter_column("media_packages", "tenant_id", existing_type=sa.String(50), nullable=False)
    op.create_unique_constraint(_BUY_KEY, "media_buys", ["media_buy_id", "tenant_id"])
    # The key the package names its buy by gains the tenant. The constraint it replaces was
    # created unnamed (initial_schema), so it is found by what it refers to.
    for foreign_key in sa.inspect(op.get_bind()).get_foreign_keys("media_packages"):
        if foreign_key["referred_table"] == "media_buys":
            op.drop_constraint(foreign_key["name"], "media_packages", type_="foreignkey")
    op.create_foreign_key(
        _BUY_FK, "media_packages", "media_buys", ["media_buy_id", "tenant_id"], ["media_buy_id", "tenant_id"]
    )
    op.add_column(
        "media_packages",
        sa.Column(
            "product_id",
            sa.String(100),
            sa.Computed("package_config ->> 'product_id'", persisted=True),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        _PRODUCT_FK,
        "media_packages",
        "products",
        ["tenant_id", "product_id"],
        ["tenant_id", "product_id"],
        ondelete="RESTRICT",
    )
    op.create_index(_PRODUCT_INDEX, "media_packages", ["tenant_id", "product_id"])


def downgrade() -> None:
    op.drop_index(_PRODUCT_INDEX, table_name="media_packages")
    op.drop_constraint(_PRODUCT_FK, "media_packages", type_="foreignkey")
    op.drop_column("media_packages", "product_id")
    op.drop_constraint(_BUY_FK, "media_packages", type_="foreignkey")
    op.create_foreign_key(None, "media_packages", "media_buys", ["media_buy_id"], ["media_buy_id"])
    op.drop_constraint(_BUY_KEY, "media_buys", type_="unique")
    op.drop_column("media_packages", "tenant_id")
