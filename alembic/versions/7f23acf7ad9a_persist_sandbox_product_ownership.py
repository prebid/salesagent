"""Persist sandbox product ownership and accepted seed fixtures

Revision ID: 7f23acf7ad9a
Revises: f25c678910d2
Create Date: 2026-12-28 21:45:50.299314

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7f23acf7ad9a"
down_revision: str | Sequence[str] | None = "f25c678910d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("contexts", sa.Column("task_id", sa.String(128)))
    op.create_unique_constraint(
        "uq_context_task_owner", "contexts", ["tenant_id", "principal_id", "account_id", "task_id"]
    )
    op.add_column("products", sa.Column("seed_principal_id", sa.String(50)))
    op.add_column("products", sa.Column("seed_account_id", sa.String(100)))
    for table in ("products", "accounts", "pricing_options"):
        op.add_column(table, sa.Column("seed_fixture", postgresql.JSONB()))
    op.create_check_constraint(
        "ck_product_seed_owner", "products", "num_nonnulls(seed_principal_id, seed_account_id, seed_fixture) IN (0, 3)"
    )


def downgrade() -> None:
    op.drop_constraint("uq_context_task_owner", "contexts", type_="unique")
    op.drop_column("contexts", "task_id")
    # Do not turn sandbox rows into ordinary inventory on downgrade.
    op.execute("DELETE FROM products WHERE seed_principal_id IS NOT NULL")
    op.drop_constraint("ck_product_seed_owner", "products", type_="check")
    for table in ("products", "accounts", "pricing_options"):
        op.drop_column(table, "seed_fixture")
    op.drop_column("products", "seed_account_id")
    op.drop_column("products", "seed_principal_id")
