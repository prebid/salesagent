"""Keep product collection bundles and their explicit targeting opt-in."""

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

revision = "407fdf419aeb"
down_revision = "7f23acf7ad9a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("collections", JSONType(), nullable=True))
    op.add_column(
        "products", sa.Column("collection_targeting_allowed", sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade() -> None:
    op.drop_column("products", "collection_targeting_allowed")
    op.drop_column("products", "collections")
