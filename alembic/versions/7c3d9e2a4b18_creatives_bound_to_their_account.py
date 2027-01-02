"""every creative is bound to the account that synced it: creatives.account_id is in the key

Revision ID: 7c3d9e2a4b18
Revises: 3cbc20ff3d72
Create Date: 2027-01-02

AdCP 3.2.7 docs/building/by-layer/L1/security.mdx :284: "Bind on create — permanently associate
each object (media buy, creative, session, etc.) with the account used on the request that
created it." The account joins the creatives key, so each account of a buyer holds its own
library. ``creative_reviews`` and ``creative_assignments`` carry it in their foreign keys to
creatives, and an assignment's account is also its buy's (a foreign key to media_buys), so a
creative is assigned only to buys on its own account.

Existing creatives take an account only where the stored rows name one:

- a creative whose assignments are all on buys of one account takes that account;
- a creative with no assignment whose principal holds a grant to exactly one account takes it.

Any other creative makes the upgrade raise with the count, as 889f77e96cb7 does for a buy
with no account: the operator assigns each an account.

A creative's workflow mapping (``object_workflow_mapping``) names the creative by its id, and
its step's context names the tenant and the principal; the mapping gains the account, which a
CHECK requires for a creative, so together they are the creative's whole key. Each existing
creative mapping takes the account of the creative it names. A mapping that names no stored
creative links a step to nothing and is deleted, as 1a88e4967119 deleted the orphan reviews
and assignments.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c3d9e2a4b18"
down_revision: str | Sequence[str] | None = "3cbc20ff3d72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CREATIVE_KEY = ["creative_id", "tenant_id", "principal_id"]
_REVIEWS_FK = "fk_creative_reviews_creative_composite"
_ASSIGNMENTS_FK = "fk_creative_assignments_creative_composite"
_BUY_ACCOUNT_FK = "fk_creative_assignments_buy_account"
_BUY_FK = "creative_assignments_media_buy_id_fkey"
_BUY_ACCOUNT_UNIQUE = "uq_media_buys_id_account"
_ACCOUNT_FK = "fk_creatives_account"
_MAPPING_CHECK = "ck_object_workflow_mapping_creative_account"


def _bind_existing_creatives() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            UPDATE creatives c SET account_id = bound.account_id
            FROM (
                SELECT ca.tenant_id, ca.principal_id, ca.creative_id, min(mb.account_id) AS account_id
                FROM creative_assignments ca JOIN media_buys mb ON mb.media_buy_id = ca.media_buy_id
                GROUP BY ca.tenant_id, ca.principal_id, ca.creative_id
                HAVING count(DISTINCT mb.account_id) = 1
            ) bound
            WHERE c.tenant_id = bound.tenant_id AND c.principal_id = bound.principal_id
                AND c.creative_id = bound.creative_id
            """
        )
    )
    conn.execute(
        sa.text(
            """
            UPDATE creatives c SET account_id = granted.account_id
            FROM (
                SELECT tenant_id, principal_id, min(account_id) AS account_id
                FROM agent_account_access
                GROUP BY tenant_id, principal_id
                HAVING count(*) = 1
            ) granted
            WHERE c.account_id IS NULL AND c.tenant_id = granted.tenant_id
                AND c.principal_id = granted.principal_id
                AND NOT EXISTS (
                    SELECT 1 FROM creative_assignments ca
                    WHERE ca.tenant_id = c.tenant_id AND ca.principal_id = c.principal_id
                        AND ca.creative_id = c.creative_id
                )
            """
        )
    )
    unbound = conn.execute(sa.text("SELECT count(*) FROM creatives WHERE account_id IS NULL")).scalar()
    if unbound:
        raise RuntimeError(
            f"{unbound} creatives name no single account: each is assigned to buys on several accounts, "
            "or is unassigned and its principal holds a grant to no account or to several; assign each an account"
        )


def _copy_creative_account(table: str) -> None:
    """Each row of *table* takes the account of the creative its (creative_id, tenant_id, principal_id) names."""
    op.get_bind().execute(
        sa.text(
            f"""
            UPDATE {table} t SET account_id = c.account_id FROM creatives c
            WHERE t.creative_id = c.creative_id AND t.tenant_id = c.tenant_id
                AND t.principal_id = c.principal_id
            """
        )
    )


def _bind_creative_mappings() -> None:
    """Each creative mapping takes its creative's account; one naming no stored creative is deleted."""
    op.add_column("object_workflow_mapping", sa.Column("account_id", sa.String(100), nullable=True))
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            UPDATE object_workflow_mapping m SET account_id = c.account_id
            FROM workflow_steps s, contexts x, creatives c
            WHERE m.object_type = 'creative' AND s.step_id = m.step_id AND x.context_id = s.context_id
                AND c.creative_id = m.object_id AND c.tenant_id = x.tenant_id AND c.principal_id = x.principal_id
            """
        )
    )
    conn.execute(sa.text("DELETE FROM object_workflow_mapping WHERE object_type = 'creative' AND account_id IS NULL"))
    op.create_check_constraint(
        _MAPPING_CHECK, "object_workflow_mapping", "object_type <> 'creative' OR account_id IS NOT NULL"
    )


def _buy_fk_on_delete() -> str | None:
    """``ON DELETE`` of the assignment's single-column foreign key to media_buys, whatever its name."""
    row = (
        op.get_bind()
        .execute(
            sa.text(
                """
                SELECT conname, confdeltype FROM pg_constraint
                WHERE conrelid = 'creative_assignments'::regclass AND confrelid = 'media_buys'::regclass
                    AND contype = 'f' AND array_length(conkey, 1) = 1
                """
            )
        )
        .first()
    )
    if row is None:
        return None
    op.drop_constraint(row[0], "creative_assignments", type_="foreignkey")
    return "CASCADE" if row[1] == "c" else None


def upgrade() -> None:
    op.add_column("creatives", sa.Column("account_id", sa.String(100), nullable=True))
    _bind_existing_creatives()

    op.drop_constraint(_REVIEWS_FK, "creative_reviews", type_="foreignkey")
    op.drop_constraint(_ASSIGNMENTS_FK, "creative_assignments", type_="foreignkey")
    op.drop_constraint("creatives_pkey", "creatives", type_="primary")
    op.alter_column("creatives", "account_id", existing_type=sa.String(100), nullable=False)
    op.create_primary_key("creatives_pkey", "creatives", [*_CREATIVE_KEY, "account_id"])
    op.create_foreign_key(
        _ACCOUNT_FK, "creatives", "accounts", ["tenant_id", "account_id"], ["tenant_id", "account_id"]
    )

    op.add_column("creative_reviews", sa.Column("account_id", sa.String(100), nullable=True))
    _copy_creative_account("creative_reviews")
    op.alter_column("creative_reviews", "account_id", existing_type=sa.String(100), nullable=False)
    op.add_column("creative_assignments", sa.Column("account_id", sa.String(100), nullable=True))
    _copy_creative_account("creative_assignments")
    op.alter_column("creative_assignments", "account_id", existing_type=sa.String(100), nullable=False)
    op.create_foreign_key(
        _REVIEWS_FK,
        "creative_reviews",
        "creatives",
        [*_CREATIVE_KEY, "account_id"],
        [*_CREATIVE_KEY, "account_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        _ASSIGNMENTS_FK,
        "creative_assignments",
        "creatives",
        [*_CREATIVE_KEY, "account_id"],
        [*_CREATIVE_KEY, "account_id"],
    )

    _bind_creative_mappings()

    on_delete = _buy_fk_on_delete()
    op.create_unique_constraint(_BUY_ACCOUNT_UNIQUE, "media_buys", ["media_buy_id", "account_id"])
    op.create_foreign_key(
        _BUY_ACCOUNT_FK,
        "creative_assignments",
        "media_buys",
        ["media_buy_id", "account_id"],
        ["media_buy_id", "account_id"],
        ondelete=on_delete,
    )


def downgrade() -> None:
    shared = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM (SELECT 1 FROM creatives GROUP BY creative_id, tenant_id, principal_id "
                "HAVING count(*) > 1) s"
            )
        )
        .scalar()
    )
    if shared:
        raise RuntimeError(
            f"{shared} creative ids are held on more than one account of their principal; "
            "the key without the account cannot hold both"
        )
    op.drop_constraint(_MAPPING_CHECK, "object_workflow_mapping", type_="check")
    op.drop_column("object_workflow_mapping", "account_id")
    op.drop_constraint(_BUY_ACCOUNT_FK, "creative_assignments", type_="foreignkey")
    op.drop_constraint(_BUY_ACCOUNT_UNIQUE, "media_buys", type_="unique")
    op.create_foreign_key(_BUY_FK, "creative_assignments", "media_buys", ["media_buy_id"], ["media_buy_id"])

    op.drop_constraint(_REVIEWS_FK, "creative_reviews", type_="foreignkey")
    op.drop_constraint(_ASSIGNMENTS_FK, "creative_assignments", type_="foreignkey")
    op.drop_column("creative_reviews", "account_id")
    op.drop_column("creative_assignments", "account_id")

    op.drop_constraint(_ACCOUNT_FK, "creatives", type_="foreignkey")
    op.drop_constraint("creatives_pkey", "creatives", type_="primary")
    op.drop_column("creatives", "account_id")
    op.create_primary_key("creatives_pkey", "creatives", _CREATIVE_KEY)
    op.create_foreign_key(
        _REVIEWS_FK, "creative_reviews", "creatives", _CREATIVE_KEY, _CREATIVE_KEY, ondelete="CASCADE"
    )
    op.create_foreign_key(_ASSIGNMENTS_FK, "creative_assignments", "creatives", _CREATIVE_KEY, _CREATIVE_KEY)
