"""preserve canonical creative assignment terms

Upgrade retains historical integer weights and legacy placement IDs verbatim.
Downgrade uses PostgreSQL integer rounding and maps unweighted NULL to the old
100 default. Publisher-less refs become legacy IDs; assignments
with any publisher-scoped ref are discarded rather than broadened to every
publisher. Their creative, package and buy rows remain. Those losses cannot be
reconstructed by a subsequent upgrade.

Revision ID: 578f77e0aae3
Revises: c82f6b9d1a40
Create Date: 2026-12-08 04:29:01.280524

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from src.core.database.json_type import JSONType

# revision identifiers, used by Alembic.
revision: str = "578f77e0aae3"
down_revision: str | Sequence[str] | None = "c82f6b9d1a40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Store omitted/fractional weights and one authoritative routing representation."""
    op.alter_column(
        "creative_assignments",
        "weight",
        existing_type=sa.Integer(),
        type_=sa.Float(),
        nullable=True,
        server_default=None,
        postgresql_using="weight::double precision",
    )
    op.add_column("creative_assignments", sa.Column("placement_refs", JSONType(), nullable=True))
    op.create_check_constraint(
        "ck_creative_assignments_one_route",
        "creative_assignments",
        "placement_refs IS NULL OR placement_ids IS NULL",
    )
    op.create_check_constraint(
        "ck_creative_assignments_refs_nonempty",
        "creative_assignments",
        "placement_refs IS NULL OR jsonb_array_length(placement_refs) >= 1",
    )


def downgrade() -> None:
    """Return to legacy terms without turning publisher-specific routes into global IDs."""
    op.execute(
        "DELETE FROM creative_assignments WHERE EXISTS ("
        "SELECT 1 FROM jsonb_array_elements(placement_refs) AS ref "
        "WHERE ref->>'publisher_domain' IS NOT NULL)"
    )
    op.drop_constraint("ck_creative_assignments_one_route", "creative_assignments", type_="check")
    op.drop_constraint("ck_creative_assignments_refs_nonempty", "creative_assignments", type_="check")
    op.execute(
        "UPDATE creative_assignments SET placement_ids = COALESCE("
        "(SELECT jsonb_agg(ref->'placement_id' ORDER BY ordinal) "
        "FROM jsonb_array_elements(placement_refs) WITH ORDINALITY AS refs(ref, ordinal)), '[]'::jsonb) "
        "WHERE placement_refs IS NOT NULL"
    )
    op.drop_column("creative_assignments", "placement_refs")
    op.alter_column(
        "creative_assignments",
        "weight",
        existing_type=sa.Float(),
        type_=sa.Integer(),
        nullable=False,
        server_default="100",
        postgresql_using="COALESCE(weight, 100)::integer",
    )
