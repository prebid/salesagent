"""GAM inventory repository: a tenant's ``gam_inventory`` rows, as a GAM sync discovered them.

A sync that holds a whole discovery writes it through
:meth:`GAMInventoryRepository.save_discovery`; the background sync writes one type at a time
through :meth:`GAMInventoryRepository.upsert`. Both build each row with :func:`inventory_row`
and write through the same batches, and :meth:`GAMInventoryRepository.mark_stale` holds the
one stale-marking statement. The background sync's full reset deletes what the tenant holds
through :meth:`GAMInventoryRepository.delete_all`. The counts and sync times the admin inventory views
show come from here too, and so do the totals the background sync reports. The rows those
views list come from here as well: every item of one type (:meth:`GAMInventoryRepository.rows`),
the ad unit tree's roots, children, search matches and their ancestors, and the items the
inventory picker lists (:meth:`GAMInventoryRepository.picker_items`). Each select, update and
delete written here takes its tenant condition from :meth:`GAMInventoryRepository._scope`, and
the two searches match a term with the same :func:`_name_or_path_contains`.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, assert_never

from sqlalchemy import ColumnElement, Select, String, delete, func, or_, select, update
from sqlalchemy.orm import Session

from src.core.database.models import GAMInventory
from src.core.database.queries import LimitedResult, execute_limited

if TYPE_CHECKING:
    from src.adapters.gam_inventory_discovery import CustomTargetingKey, CustomTargetingValue, GAMInventoryDiscovery

logger = logging.getLogger(__name__)

#: Rows written per commit, so a large inventory is held neither in memory nor in one transaction.
BATCH_SIZE = 500

#: How long before a sync's own time an item must have last synced to be marked stale by it.
#: The sync stamps every row it writes with that time, so the margin keeps its own rows live.
STALE_GRACE = timedelta(seconds=1)

#: The GAM id of the ad unit above an ad unit, as its metadata stores it; NULL for a root.
#: PostgreSQL's ``->>`` answers NULL for a null value and for a missing key alike.
_PARENT_ID = GAMInventory.inventory_metadata["parent_id"].as_string()


def _name_or_path_contains(term: str) -> ColumnElement[bool]:
    """Whether an item's name or its path contains *term*, whatever its case.

    How a search term matches an item, for the ad unit tree's search and the inventory
    picker's alike.
    """
    pattern = f"%{term}%"
    return or_(GAMInventory.name.ilike(pattern), func.cast(GAMInventory.path, String).ilike(pattern))


#: The kinds of GAM item a sync discovers on their own, as ``gam_inventory.inventory_type`` stores them.
DiscoveredInventoryType = Literal["ad_unit", "placement", "label", "custom_targeting_key", "audience_segment"]

#: Every kind of row the sync writes: a discovered item, or a targeting value, which comes with its key.
InventoryType = Literal[DiscoveredInventoryType, "custom_targeting_value"]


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


def inventory_row(
    tenant_id: str, inventory_type: DiscoveredInventoryType, item: Any, sync_time: datetime
) -> dict[str, Any]:
    """The ``gam_inventory`` row of one discovered *item* of *inventory_type*, synced at *sync_time*."""
    if inventory_type == "ad_unit":
        path, status = item.path, item.status.value
        metadata = {
            "ad_unit_code": item.ad_unit_code,
            "parent_id": item.parent_id,
            "description": item.description,
            "target_window": item.target_window,
            "explicitly_targeted": item.explicitly_targeted,
            "has_children": item.has_children,
            "sizes": item.sizes,
            "effective_applied_labels": item.effective_applied_labels,
        }
    elif inventory_type == "placement":
        path, status = [item.name], item.status  # Placements don't have hierarchy
        metadata = {
            "placement_code": item.placement_code,
            "description": item.description,
            "is_ad_sense_targeting_enabled": item.is_ad_sense_targeting_enabled,
            "ad_unit_ids": item.ad_unit_ids,
            "targeting_description": item.targeting_description,
        }
    elif inventory_type == "label":
        path, status = [item.name], "ACTIVE" if item.is_active else "INACTIVE"
        metadata = {"description": item.description, "ad_category": item.ad_category, "label_type": item.label_type}
    elif inventory_type == "custom_targeting_key":
        path, status = [item.display_name], item.status
        metadata = {
            "display_name": item.display_name,
            "type": item.type,  # PREDEFINED or FREEFORM
            "reportable_type": item.reportable_type,
        }
    elif inventory_type == "audience_segment":
        path, status = [item.type, item.name], item.status  # e.g. ["FIRST_PARTY", "Sports Enthusiasts"]
        metadata = {
            "description": item.description,
            "category_ids": item.category_ids,
            "type": item.type,  # FIRST_PARTY or THIRD_PARTY
            "size": item.size,
            "data_provider_name": item.data_provider_name,
            "segment_type": item.segment_type,  # RULE_BASED, SHARED, etc.
        }
    else:
        assert_never(inventory_type)
    return _row(tenant_id, inventory_type, item.id, item.name, path, status, metadata, sync_time)


def targeting_value_row(
    tenant_id: str, value: CustomTargetingValue, key: CustomTargetingKey, sync_time: datetime
) -> dict[str, Any]:
    """The ``gam_inventory`` row of the custom targeting *value* of *key*, synced at *sync_time*."""
    metadata = {
        "custom_targeting_key_id": value.custom_targeting_key_id,
        "display_name": value.display_name,
        "match_type": value.match_type,
        "key_name": key.name,
        "key_display_name": key.display_name,
    }
    path = [key.display_name, value.display_name]
    return _row(tenant_id, "custom_targeting_value", value.id, value.name, path, value.status, metadata, sync_time)


def _row(
    tenant_id: str,
    inventory_type: InventoryType,
    inventory_id: str,
    name: str,
    path: list[str],
    status: str,
    metadata: dict[str, Any],
    sync_time: datetime,
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "inventory_type": inventory_type,
        "inventory_id": inventory_id,
        "name": name,
        "path": path,
        "status": status,
        "inventory_metadata": metadata,
        "last_synced": sync_time,
    }


def _parent_id(unit: GAMInventory) -> str | None:
    """The GAM id of the ad unit above *unit*, or ``None`` for a root or a row whose metadata is no document."""
    metadata = unit.inventory_metadata
    return metadata.get("parent_id") if isinstance(metadata, dict) else None


class GAMInventoryRepository:
    """Tenant-scoped access to synced GAM inventory.

    All queries filter by tenant_id automatically, and every write is to that tenant.

    WHAT COMMITS WHEN. The row writes (:meth:`save_discovery`, :meth:`upsert`) commit each
    batch of :data:`BATCH_SIZE` as they go, on the session they were given, so a large
    inventory is never one transaction. The single-statement writes (:meth:`mark_stale`,
    :meth:`delete_all`) commit nothing: the unit of work that called them does. A sync is
    therefore not atomic. One that fails partway keeps every batch written before the
    failure, and a full background sync, which deletes first, leaves the tenant holding only
    the types it wrote before it failed.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def save_discovery(self, discovery: GAMInventoryDiscovery) -> None:
        """Write every item *discovery* holds as this tenant's inventory, and mark what it no longer names stale.

        A row this tenant already has for an item is updated in place. Each type is
        committed in batches of :data:`BATCH_SIZE`, so a failure keeps the batches written
        before it. Ad units the discovery no longer names stay as they are; every other
        type is marked ``STALE``, committed when the unit of work closes.
        """
        sync_time = datetime.now(UTC)
        tenant_id = self._tenant_id
        existing_ids = self._held_row_ids()

        if not discovery.placements:
            logger.warning(
                f"No placements found in discovery object for tenant {tenant_id}. "
                f"This could indicate: (1) no placements exist in GAM, (2) placement discovery failed, "
                f"or (3) all placements are ARCHIVED"
            )

        inserted = updated = 0
        for rows in self._rows_by_type(discovery, sync_time):
            batch_inserted, batch_updated = self._write(rows, existing_ids)
            inserted += batch_inserted
            updated += batch_updated

        self.mark_stale(sync_time)
        logger.info(f"Saved inventory to database: {inserted} new, {updated} updated (batched)")

    def upsert(self, inventory_type: DiscoveredInventoryType, items: Iterable[Any], sync_time: datetime) -> None:
        """Write the discovered *items* of one type as this tenant's inventory, synced at *sync_time*.

        What the streaming sync writes a type with, as it discovers it. A row this tenant
        already has for an item is updated in place, and the rows are committed in batches of
        :data:`BATCH_SIZE`, as :meth:`save_discovery` commits them. Nothing is marked stale:
        the caller decides whether what it did not discover is gone (:meth:`mark_stale`).
        """
        rows = (inventory_row(self._tenant_id, inventory_type, item, sync_time) for item in items)
        self._write(rows, self._held_row_ids(inventory_type))

    def mark_stale(self, sync_time: datetime) -> None:
        """Mark every item the sync at *sync_time* did not write as ``STALE``, ad units excepted.

        A full sync calls it once it has written what GAM returned, so an item GAM no longer
        returns stops reading as live. An item counts as not written when it last synced more
        than :data:`STALE_GRACE` before *sync_time*. An ad unit is never marked: it keeps the
        status it has. Nothing is committed.
        """
        self._session.execute(
            update(GAMInventory)
            .where(
                *self._scope(),
                GAMInventory.last_synced < sync_time - STALE_GRACE,
                GAMInventory.inventory_type != "ad_unit",
            )
            .values(status="STALE")
        )

    def _scope(self, *inventory_types: str, status: str | None = None) -> tuple[ColumnElement[bool], ...]:
        """The conditions that narrow a statement to this tenant's items.

        *inventory_types* narrows them to those types, every type when none is given, and
        *status* to the items in that status. Each select, and the stale-marking and delete
        statements, take their tenant condition from here, so what keeps one tenant's inventory
        from another's is written once. The batch writes go by the row ids one of those selects read.
        """
        conditions: list[ColumnElement[bool]] = [GAMInventory.tenant_id == self._tenant_id]
        if inventory_types:
            conditions.append(GAMInventory.inventory_type.in_(inventory_types))
        if status is not None:
            conditions.append(GAMInventory.status == status)
        return tuple(conditions)

    def _held_row_ids(self, *inventory_types: InventoryType) -> dict[tuple[str, str], int]:
        """The row id of every item the tenant holds, keyed by its type and GAM id; *inventory_types* narrows it to those types."""
        stmt = select(GAMInventory.inventory_type, GAMInventory.inventory_id, GAMInventory.id).where(
            *self._scope(*inventory_types)
        )
        return {(kind, inventory_id): row_id for kind, inventory_id, row_id in self._session.execute(stmt).tuples()}

    def _rows_by_type(
        self, discovery: GAMInventoryDiscovery, sync_time: datetime
    ) -> Iterator[Iterator[dict[str, Any]]]:
        """The rows of *discovery*, one group per type; a custom targeting key's values follow the key."""
        tenant_id = self._tenant_id
        hierarchy_free: tuple[tuple[DiscoveredInventoryType, dict[str, Any]], ...] = (
            ("ad_unit", discovery.ad_units),
            ("placement", discovery.placements),
            ("label", discovery.labels),
        )
        for inventory_type, items in hierarchy_free:
            yield (inventory_row(tenant_id, inventory_type, item, sync_time) for item in items.values())
        yield (
            row
            for key in discovery.custom_targeting_keys.values()
            for row in (
                inventory_row(tenant_id, "custom_targeting_key", key, sync_time),
                *(
                    targeting_value_row(tenant_id, value, key, sync_time)
                    for value in discovery.custom_targeting_values.get(key.id, [])
                ),
            )
        )
        yield (
            inventory_row(tenant_id, "audience_segment", segment, sync_time)
            for segment in discovery.audience_segments.values()
        )

    def _write(self, rows: Iterable[dict[str, Any]], existing_ids: dict[tuple[str, str], int]) -> tuple[int, int]:
        """Insert or update *rows*, committing every :data:`BATCH_SIZE` rows and once at the end.

        Returns:
            How many rows were inserted, and how many updated.
        """
        inserted = updated = 0
        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        for row in rows:
            row_id = existing_ids.get((row["inventory_type"], row["inventory_id"]))
            if row_id is None:
                to_insert.append(row)
            else:
                to_update.append({**row, "id": row_id})
            if len(to_insert) + len(to_update) >= BATCH_SIZE:
                inserted, updated = inserted + len(to_insert), updated + len(to_update)
                self._commit_batch(to_insert, to_update)
        inserted, updated = inserted + len(to_insert), updated + len(to_update)
        self._commit_batch(to_insert, to_update)
        return inserted, updated

    def _commit_batch(self, to_insert: list[dict[str, Any]], to_update: list[dict[str, Any]]) -> None:
        """Write and commit one batch, then empty it."""
        if to_insert:
            self._session.bulk_insert_mappings(GAMInventory.__mapper__, to_insert)
        if to_update:
            self._session.bulk_update_mappings(GAMInventory.__mapper__, to_update)
        self._session.commit()
        to_insert.clear()
        to_update.clear()

    def delete_all(self) -> None:
        """Delete every synced item the tenant holds, of every type and status.

        The background sync in ``full`` mode calls it before it writes what GAM returns.
        Nothing is committed.
        """
        self._session.execute(delete(GAMInventory).where(*self._scope()))

    def inventory_ids_by_name(self, inventory_type: InventoryType) -> dict[str, str]:
        """The GAM ``inventory_id`` of every synced item of *inventory_type*, keyed by its name."""
        stmt = select(GAMInventory.name, GAMInventory.inventory_id).where(*self._scope(inventory_type))
        return dict(self._session.execute(stmt).tuples().all())

    def _of_type(self, inventory_type: InventoryType, *, status: str | None = None) -> Select[tuple[GAMInventory]]:
        """This tenant's items of *inventory_type*, unordered; *status* narrows them to the items in that status."""
        return select(GAMInventory).where(*self._scope(inventory_type, status=status))

    def rows(self, inventory_type: InventoryType) -> Sequence[GAMInventory]:
        """Every synced item of *inventory_type* the tenant holds, whatever its status."""
        return self._session.scalars(self._of_type(inventory_type)).all()

    def _active_ad_units(self) -> Select[tuple[GAMInventory]]:
        """The tenant's ``ACTIVE`` ad units by name: what every read of the ad unit tree selects from."""
        return self._of_type("ad_unit", status="ACTIVE").order_by(GAMInventory.name)

    def root_ad_units(self, limit: int) -> LimitedResult:
        """The ``ACTIVE`` ad units with no parent, by name: at most *limit*, and whether that cut the list."""
        return execute_limited(self._session, self._active_ad_units().where(_PARENT_ID.is_(None)), limit)

    def child_ad_units(self, parent_id: str, limit: int) -> LimitedResult:
        """The ``ACTIVE`` ad units directly under *parent_id*, by name: at most *limit*, and whether that cut the list."""
        return execute_limited(self._session, self._active_ad_units().where(_PARENT_ID == parent_id), limit)

    def search_ad_units(self, term: str, limit: int) -> LimitedResult:
        """The ``ACTIVE`` ad units whose name or path contains *term*, whatever its case, by name.

        At most *limit*, and whether that cut the list.
        """
        return execute_limited(self._session, self._active_ad_units().where(_name_or_path_contains(term)), limit)

    def ancestors_of(self, units: Sequence[GAMInventory]) -> list[GAMInventory]:
        """Every item above *units* in the ad unit tree that *units* does not already name, whatever its status.

        Walks up one level per query: the parents of *units*, then their parents, until a
        level names no item not already read. Only ad units are read: another type may hold
        the same GAM id (``uq_gam_inventory`` includes the type) and is no part of the tree.
        """
        seen = {unit.inventory_id for unit in units}
        ancestors: list[GAMInventory] = []
        level: Sequence[GAMInventory] = units
        while to_fetch := {parent for unit in level if (parent := _parent_id(unit))} - seen:
            level = self._session.scalars(
                select(GAMInventory).where(*self._scope("ad_unit"), GAMInventory.inventory_id.in_(to_fetch))
            ).all()
            ancestors.extend(level)
            seen |= to_fetch
        return ancestors

    def picker_items(
        self,
        inventory_types: Collection[str],
        *,
        status: str | None = None,
        term: str = "",
        inventory_ids: Collection[str] | None = None,
        limit: int | None = None,
    ) -> LimitedResult:
        """The items the inventory picker lists, by type and then name.

        *inventory_types* narrows them to those types (every type when empty) and *status* to
        one status. A *term* keeps the items whose name or path contains it, as the ad unit
        tree's search matches one (:meth:`search_ad_units`), and *inventory_ids* the items
        under those GAM ids. At most *limit* when one is given, and whether that cut the list.
        """
        stmt = select(GAMInventory).where(*self._scope(*inventory_types, status=status))
        if term:
            stmt = stmt.where(_name_or_path_contains(term))
        if inventory_ids is not None:
            stmt = stmt.where(GAMInventory.inventory_id.in_(inventory_ids))
        stmt = stmt.order_by(GAMInventory.inventory_type, GAMInventory.name)
        if limit is None:
            return LimitedResult(list(self._session.scalars(stmt).all()), truncated=False)
        return execute_limited(self._session, stmt, limit)

    def counts(self) -> InventoryCounts:
        """How many synced items there are of each inventory type, per status."""
        stmt = (
            select(GAMInventory.inventory_type, GAMInventory.status, func.count())
            .where(*self._scope())
            .group_by(GAMInventory.inventory_type, GAMInventory.status)
        )
        by_type_and_status: dict[str, dict[str, int]] = {}
        for inventory_type, status, count in self._session.execute(stmt).tuples():
            by_type_and_status.setdefault(inventory_type, {})[status] = count
        return InventoryCounts(by_type_and_status)

    def last_synced_at(self, *inventory_types: InventoryType) -> datetime | None:
        """When the most recently synced item was synced; None before the first sync.

        *inventory_types* narrows it to the items of those types.
        """
        return self._session.scalar(select(func.max(GAMInventory.last_synced)).where(*self._scope(*inventory_types)))
