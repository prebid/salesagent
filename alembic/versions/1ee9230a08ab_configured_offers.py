"""Bind time-limited targeting offers to a buyer and a catalog row."""

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

revision = "1ee9230a08ab"
down_revision = "5c2e8a1f9b47"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "configured_offers",
        sa.Column("tenant_id", sa.String(50), primary_key=True),
        sa.Column("offer_id", sa.String(100), primary_key=True),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("principal_id", sa.String(100), nullable=False),
        sa.Column("account_id", sa.String(100)),
        sa.Column("targeting", JSONType(), nullable=False),
        sa.Column("prices", JSONType(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"], ["products.tenant_id", "products.product_id"], ondelete="CASCADE"
        ),
    )
    op.create_index("ix_configured_offer_expiry", "configured_offers", ["tenant_id", "expires_at"])


def downgrade() -> None:
    op.drop_index("ix_configured_offer_expiry", table_name="configured_offers")
    op.drop_table("configured_offers")
