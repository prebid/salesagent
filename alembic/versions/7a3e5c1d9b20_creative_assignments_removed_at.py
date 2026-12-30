"""a removed creative assignment is archived: creative_assignments.removed_at

Revision ID: 7a3e5c1d9b20
Revises: 3cbc20ff3d72
Create Date: 2026-12-30

Removing a creative from a package (update_media_buy.mdx v3.2.7, ``remove_creative``) stamps the
assignment's ``removed_at`` instead of deleting the row, so what the creative delivered on that
package stays answerable. The one current assignment of a creative on a package is unique; any
number of removed ones may sit beside it, so a creative assigned again after a removal gets a new
row and the removed period stays recorded.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7a3e5c1d9b20"
down_revision: str | Sequence[str] | None = "3cbc20ff3d72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "creative_assignments"
_UNIQUE = "uq_creative_assignment"
_CURRENT_UNIQUE = "uq_creative_assignment_current"
_KEY = ["tenant_id", "creative_id", "media_buy_id", "package_id"]


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint(_UNIQUE, _TABLE, type_="unique")
    op.create_index(_CURRENT_UNIQUE, _TABLE, _KEY, unique=True, postgresql_where=sa.text("removed_at IS NULL"))


def downgrade() -> None:
    # The old unique constraint allows one row per creative and package, so the removed rows
    # beside a current one cannot stay: the downgrade discards the archive.
    op.execute(sa.text(f"DELETE FROM {_TABLE} WHERE removed_at IS NOT NULL"))
    op.drop_index(_CURRENT_UNIQUE, table_name=_TABLE)
    op.create_unique_constraint(_UNIQUE, _TABLE, _KEY)
    op.drop_column(_TABLE, "removed_at")
