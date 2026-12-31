"""an archived creative keeps its review state: creatives.archived_at

Revision ID: 9c2d4e6f8a10
Revises: 7a3e5c1d9b20
Create Date: 2026-12-30

Archive becomes a lifecycle fact beside the review state. sync_creatives ``delete_missing`` stamps
``creatives.archived_at`` and leaves ``status`` as it was, so an archived creative keeps serving
where it is already assigned with the review state it had, takes no new assignment, and reads
``archived`` on the wire. enums/creative-status.json (AdCP 3.2.7): "Archived creatives retain
their data and may be unarchived back to approved by the buyer."

Backfill: a row stored with ``status = 'archived'`` gets ``archived_at`` from its ``updated_at``
(the time it was archived, or now when that is missing) and a review state: ``approved`` where
``approved_at`` is set, because the seller approved it before it was archived, and
``pending_review`` otherwise, so the backfill grants no serving that was not proven. Known limit:
a creative approved, later rejected and then archived keeps its ``approved_at`` and comes back
``approved``; nothing in the row records the rejection.

A check constraint then keeps ``archived`` out of ``status``. The downgrade writes ``archived``
back into ``status`` for every archived row, which loses the review state it had.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9c2d4e6f8a10"
down_revision: str | Sequence[str] | None = "7a3e5c1d9b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("creatives", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        sa.text(
            "UPDATE creatives SET archived_at = COALESCE(updated_at, now()), "
            "status = CASE WHEN approved_at IS NOT NULL THEN 'approved' ELSE 'pending_review' END "
            "WHERE status = 'archived'"
        )
    )
    op.create_check_constraint("ck_creatives_status_not_archived", "creatives", "status <> 'archived'")


def downgrade() -> None:
    op.drop_constraint("ck_creatives_status_not_archived", "creatives", type_="check")
    op.execute(sa.text("UPDATE creatives SET status = 'archived' WHERE archived_at IS NOT NULL"))
    op.drop_column("creatives", "archived_at")
