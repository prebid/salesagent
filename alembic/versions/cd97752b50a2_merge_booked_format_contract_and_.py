"""merge booked format contract and signing heads

Revision ID: cd97752b50a2
Revises: a3a9e980762e, b8d3e5f1a207
Create Date: 2026-12-03 02:08:46.295868

Both revisions descend from e36bcd73e4b0 and are already on main. The booked
contract revision updates media_packages; the signing revision adds a principals
column and principal_signing_keyids. Their operations are disjoint, so this
revision only reconciles the graph for ``alembic upgrade head``. Neither shipped
revision is changed.
"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "cd97752b50a2"
down_revision: str | Sequence[str] | None = ("a3a9e980762e", "b8d3e5f1a207")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Join the disjoint branches; their revisions own all schema changes."""


def downgrade() -> None:
    """Restore both branch tips; this revision introduced no schema operations."""
