"""Retire sandbox audit evidence with the seeded product or creative."""

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

revision = "57b0a47be92f"
down_revision = "7f23acf7ad9a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sandbox_creative_audits",
        sa.Column("tenant_id", sa.String(50), primary_key=True),
        sa.Column("principal_id", sa.String(100), primary_key=True),
        sa.Column("account_id", sa.String(100), primary_key=True),
        sa.Column("creative_id", sa.String(100), primary_key=True),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("observations", JSONType(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"], ["products.tenant_id", "products.product_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["creative_id", "tenant_id", "principal_id"],
            ["creatives.creative_id", "creatives.tenant_id", "creatives.principal_id"],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("sandbox_creative_audits")
