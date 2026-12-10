"""products.enforced_policies

Revision ID: 5c2e8a1f9b47
Revises: cd97752b50a2
Create Date: 2026-12-08 12:00:00.000000

core/product.json ``enforced_policies``: the registry policy IDs the seller enforces for a
product. get_products serves the column as stored and filters on it for the request's
``required_policies`` (#2822).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

# revision identifiers, used by Alembic.
revision: str = "5c2e8a1f9b47"
down_revision: str | Sequence[str] | None = "cd97752b50a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable products.enforced_policies column."""
    op.add_column("products", sa.Column("enforced_policies", JSONType(), nullable=True))


def downgrade() -> None:
    """Drop products.enforced_policies."""
    op.drop_column("products", "enforced_policies")
