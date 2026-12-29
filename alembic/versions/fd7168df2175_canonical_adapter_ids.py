"""stored adapter ids are canonical: lowercase, and "gam" is "google_ad_manager"

Revision ID: fd7168df2175
Revises: 889f77e96cb7
Create Date: 2026-12-29

The adapter registry is built from each adapter module's ``ID`` and keeps no alias (#2523). The
registry it replaces also resolved the alias ``gam`` and looked every id up lowercased, so an
``adapter_config`` record or a tenant's ``ad_server`` could hold ``gam``, ``GAM`` or
``Google_Ad_Manager`` and still be served: the settings API saved the id it was sent, and the
super-admin tenant form saved its field unchanged. The readers after this revision compare a
stored id with the registry's as written, so this rewrites those spellings to the canonical ids
in ``adapter_config.adapter_type`` and ``tenants.ad_server``. Data only; no schema change.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "fd7168df2175"
down_revision: str | Sequence[str] | None = "889f77e96cb7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen at authoring time: the alias the registry resolved, and the id it resolved to.
_ALIASES = {"gam": "google_ad_manager"}
_COLUMNS = (("adapter_config", "adapter_type"), ("tenants", "ad_server"))


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.execute(f"UPDATE {table} SET {column} = lower({column}) WHERE {column} <> lower({column})")
        for alias, adapter_id in _ALIASES.items():
            op.execute(f"UPDATE {table} SET {column} = '{adapter_id}' WHERE {column} = '{alias}'")


def downgrade() -> None:
    """Restore nothing: every spelling the upgrade rewrote named the same adapter as the id it holds.

    The original casing and the alias are recorded nowhere, and the registry before this revision
    resolves the canonical ids as well, so the rows it reads after a downgrade still name their
    adapter. Re-creating the old spellings would invent data. The explicit ``return`` keeps the
    body non-empty for the migration-completeness guard without executing an empty statement.
    """
    return
