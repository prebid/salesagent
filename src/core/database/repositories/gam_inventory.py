"""GAM inventory repository — tenant-scoped reads and writes on ``gam_inventory``.

``gam_inventory`` is the synced copy of a tenant's Google Ad Manager inventory. The sync
(``GAMInventoryService``) builds each row with :meth:`GAMInventoryRepository.build_row`,
writes them through :meth:`GAMInventoryRepository.upsert` and marks what a full sync did
not return through :meth:`GAMInventoryRepository.mark_stale`, on its own session, and
commits each batch itself. The background sync's full reset deletes what the tenant holds
through :meth:`GAMInventoryRepository.delete_all`. The counts and sync times the admin
inventory views show come from here too, and so do the totals the background sync reports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from src.core.database.models import GAMInventory

#: The kinds of GAM item the sync writes, as ``gam_inventory.inventory_type`` stores them.
InventoryType = Literal[
    "ad_unit", "placement", "label", "custom_targeting_key", "custom_targeting_value", "audience_segment"
]

#: The columns of ``uq_gam_inventory``: what names one synced item, so an upsert never rewrites them.
_ITEM_KEY = ("tenant_id", "inventory_type", "inventory_id")

#: The columns a sync writes on an item beside that key: the rest of what
#: :meth:`GAMInventoryRepository.build_row` takes, and what an upsert rewrites on a held item.
_SYNCED_COLUMNS = ("name", "path", "status", "inventory_metadata", "last_synced")


@dataclass(frozen=True)
class InventoryCounts:
    """How many synced items a tenant holds, per inventory type and status (:meth:`GAMInventoryRepository.counts`)."""

    by_type_and_status: dict[str, dict[str, int]]

    def total(self, inventory_type: InventoryType | None = None, *, status: str | None = None) -> int:
        """How many items there are; *inventory_type* and *status* each narrow the count to one value."""
        return sum(
            count
            for kind, statuses in self.by_type_and_status.items()
            if inventory_type is None or kind == inventory_type
            for state, count in statuses.items()
            if status is None or state == status
        )

    def by_type(self) -> dict[str, int]:
        """How many items there are of each inventory type the tenant holds, every status included."""
        return {kind: sum(statuses.values()) for kind, statuses in self.by_type_and_status.items()}


class GAMInventoryRepository:
    """Tenant-scoped access to synced GAM inventory.

    All queries filter by tenant_id automatically, and every write is to that tenant.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @staticmethod
    def build_row(
        *,
        inventory_type: InventoryType,
        inventory_id: str,
        name: str,
        path: list[str],
        status: str,
        inventory_metadata: dict[str, Any],
        last_synced: datetime,
    ) -> GAMInventory:
        """The row of one synced item, unattached: what :meth:`upsert` writes.

        The one place under ``src/`` a ``gam_inventory`` row is constructed, so the sync states
        the same columns for every kind of item. The row names no tenant: ``upsert`` writes it
        to its own repository's.
        """
        return GAMInventory(
            inventory_type=inventory_type,
            inventory_id=inventory_id,
            name=name,
            path=path,
            status=status,
            inventory_metadata=inventory_metadata,
            last_synced=last_synced,
        )

    def upsert(self, rows: Sequence[GAMInventory]) -> None:
        """Write *rows*: insert each item the tenant does not hold, and update the one it does in place.

        *rows* come from :meth:`build_row` and stay unattached: their columns are read into one
        statement and no row joins the session. ``uq_gam_inventory`` (tenant, type, GAM id) is
        the conflict key, so a held item keeps its row id and no read of the held ids comes
        first. An update rewrites the synced columns and never that key. Each row is written to
        this repository's tenant. Nothing is committed: the caller owns the transaction.

        Every row draws an id from the table's sequence, a held one included, as PostgreSQL
        does for any ``INSERT ... ON CONFLICT``. The background sync in ``full`` mode already
        draws one per item, since it deletes the tenant's rows (:meth:`delete_all`) before
        writing them.
        """
        if not rows:
            return
        values = [
            {
                "tenant_id": self._tenant_id,
                **{column: getattr(row, column) for column in (*_ITEM_KEY[1:], *_SYNCED_COLUMNS)},
            }
            for row in rows
        ]
        insert = pg_insert(GAMInventory)
        updated = {column: insert.excluded[column] for column in _SYNCED_COLUMNS}
        # ON CONFLICT runs no column ``onupdate``, so the update stamps updated_at itself. The
        # rows go as one executemany, which SQLAlchemy batches under one compiled statement: a
        # VALUES list per batch compiles anew each time and measured three times slower.
        self._session.execute(
            insert.on_conflict_do_update(constraint="uq_gam_inventory", set_={**updated, "updated_at": func.now()}),
            values,
        )

    def mark_stale(self, synced_before: datetime) -> None:
        """Mark every item last synced before *synced_before* as ``STALE``, ad units excepted.

        A full sync calls it once it has written what GAM returned, so an item GAM no longer
        returns stops reading as live. An ad unit is never marked: it keeps the status it has.
        Nothing is committed.
        """
        self._session.execute(
            update(GAMInventory)
            .where(
                GAMInventory.tenant_id == self._tenant_id,
                GAMInventory.last_synced < synced_before,
                GAMInventory.inventory_type != "ad_unit",
            )
            .values(status="STALE")
        )

    def delete_all(self) -> None:
        """Delete every synced item the tenant holds, of every type and status.

        The background sync in ``full`` mode calls it before it writes what GAM returns.
        Nothing is committed.
        """
        self._session.execute(delete(GAMInventory).where(GAMInventory.tenant_id == self._tenant_id))

    def inventory_ids_by_name(self, inventory_type: InventoryType) -> dict[str, str]:
        """The GAM ``inventory_id`` of every synced item of *inventory_type*, keyed by its name."""
        stmt = select(GAMInventory.name, GAMInventory.inventory_id).where(
            GAMInventory.tenant_id == self._tenant_id,
            GAMInventory.inventory_type == inventory_type,
        )
        return dict(self._session.execute(stmt).tuples().all())

    def counts(self) -> InventoryCounts:
        """How many synced items there are of each inventory type, per status."""
        stmt = (
            select(GAMInventory.inventory_type, GAMInventory.status, func.count())
            .where(GAMInventory.tenant_id == self._tenant_id)
            .group_by(GAMInventory.inventory_type, GAMInventory.status)
        )
        by_type_and_status: dict[str, dict[str, int]] = {}
        for inventory_type, status, count in self._session.execute(stmt).tuples():
            by_type_and_status.setdefault(inventory_type, {})[status] = count
        return InventoryCounts(by_type_and_status)

    def last_synced_at(self, inventory_type: InventoryType | None = None) -> datetime | None:
        """When the most recently synced item was synced; None before the first sync.

        *inventory_type* narrows it to one type.
        """
        stmt = select(func.max(GAMInventory.last_synced)).where(GAMInventory.tenant_id == self._tenant_id)
        if inventory_type is not None:
            stmt = stmt.where(GAMInventory.inventory_type == inventory_type)
        return self._session.scalar(stmt)
