"""backfill an adapter_config record for every tenant that names its ad server only in tenants.ad_server

Revision ID: 5b1e7c2d9a40
Revises: fd7168df2175
Create Date: 2026-12-13

The ``adapter_config`` record becomes the one source for which ad server a tenant uses
(#2523): the adapter factory reads it and nothing reads ``tenants.ad_server``. Until now the
factory fell back to the column when a tenant had no record, and the super-admin
``create_tenant`` page wrote the column without a record, so such tenants exist. This writes
each of them the record the column describes, so they keep the ad server they run on. Data
only; no schema change (owner ruling 2026-12-13).

A tenant whose column is empty has chosen no ad server and gets no record. A tenant that has a
record keeps it: the record has always won over the column.

The downgrade does not delete the records, because nothing tells a backfilled record from one
an operator wrote since, and code before this revision reads a record first. It writes the
column back from the record where the column is empty, because that code still reads the
column for the ``get_products`` defaults.
"""

from collections.abc import Sequence

from sqlalchemy import text

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b1e7c2d9a40"
down_revision: str | Sequence[str] | None = "fd7168df2175"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Write the record ``tenants.ad_server`` describes for each tenant that has none."""
    # The three approval flags are the ORM defaults an AdapterConfig row is created with.
    op.execute(
        text(
            "INSERT INTO adapter_config (tenant_id, adapter_type, gam_manual_approval_required, "
            "kevel_manual_approval_required, mock_manual_approval_required) "
            "SELECT t.tenant_id, t.ad_server, false, false, false FROM tenants t "
            "WHERE t.ad_server IS NOT NULL AND t.ad_server <> '' "
            "AND NOT EXISTS (SELECT 1 FROM adapter_config a WHERE a.tenant_id = t.tenant_id)"
        )
    )


def downgrade() -> None:
    """Write ``tenants.ad_server`` from the record where the column is empty."""
    op.execute(
        text(
            "UPDATE tenants SET ad_server = a.adapter_type FROM adapter_config a "
            "WHERE a.tenant_id = tenants.tenant_id AND (tenants.ad_server IS NULL OR tenants.ad_server = '')"
        )
    )
