"""every media buy is on an account: media_buys.account_id is NOT NULL

Revision ID: 889f77e96cb7
Revises: 3cbc20ff3d72
Create Date: 2026-12-22

Every request that creates a buy names its account (create-media-buy-request.json, v3.2.7,
``/required``), and the column now says so. The account a buy is on can no longer be deleted
from under it: the foreign key to accounts loses ON DELETE SET NULL.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "889f77e96cb7"
down_revision: str | Sequence[str] | None = "3cbc20ff3d72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FK = "fk_media_buys_account"


def upgrade() -> None:
    unassigned = op.get_bind().execute(sa.text("SELECT count(*) FROM media_buys WHERE account_id IS NULL")).scalar()
    if unassigned:
        raise RuntimeError(f"{unassigned} media buys have no account_id; assign each an account")
    op.drop_constraint(_FK, "media_buys", type_="foreignkey")
    op.create_foreign_key(_FK, "media_buys", "accounts", ["tenant_id", "account_id"], ["tenant_id", "account_id"])
    op.alter_column("media_buys", "account_id", existing_type=sa.String(100), nullable=False)


def downgrade() -> None:
    op.alter_column("media_buys", "account_id", existing_type=sa.String(100), nullable=True)
    op.drop_constraint(_FK, "media_buys", type_="foreignkey")
    op.create_foreign_key(
        _FK,
        "media_buys",
        "accounts",
        ["tenant_id", "account_id"],
        ["tenant_id", "account_id"],
        ondelete="SET NULL",
    )
