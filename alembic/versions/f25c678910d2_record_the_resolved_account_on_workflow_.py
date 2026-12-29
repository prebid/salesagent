"""record the resolved account on workflow contexts

Revision ID: f25c678910d2
Revises: 5c2e8a1f9b47
Create Date: 2026-12-28 21:47:10.999321

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f25c678910d2"
down_revision: str | Sequence[str] | None = "5c2e8a1f9b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Preserve existing principal-only contexts without guessing ownership from request JSON."""
    op.add_column("contexts", sa.Column("account_id", sa.String(length=100), nullable=True))
    op.create_foreign_key(
        "fk_contexts_account",
        "contexts",
        "accounts",
        ["tenant_id", "account_id"],
        ["tenant_id", "account_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    """Return to principal-only context ownership."""
    op.drop_constraint("fk_contexts_account", "contexts", type_="foreignkey")
    op.drop_column("contexts", "account_id")
