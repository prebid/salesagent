"""Integration tests for GAMInventoryRepository against real PostgreSQL.

The subject is a repository contract -- tenant scoping, the key a sync writes a synced item
by, the counts the admin inventory views show -- which no wire carries, so BDD cannot reach
it. The last three classes grade the writes the background sync makes one step at a time: a
type written again updates the items the tenant holds in place, a full sync marks what GAM
no longer returns, and a full reset deletes what the tenant holds.
``test_gam_inventory_save.py`` grades ``save_discovery``, which writes a whole discovery.
"""

from datetime import UTC, datetime, timedelta

import pytest

from src.adapters.gam_inventory_discovery import Label
from src.core.database.repositories.gam_inventory import STALE_GRACE, GAMInventoryRepository
from tests.factories import GAMInventoryFactory, TenantFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class TestGAMInventoryRepository:
    def test_inventory_ids_by_name_read_one_type(self, factory_session):
        tenant = TenantFactory()
        GAMInventoryFactory(tenant=tenant, inventory_type="custom_targeting_key", inventory_id="11", name="genre")
        GAMInventoryFactory(tenant=tenant, inventory_type="custom_targeting_key", inventory_id="12", name="section")
        GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="13", name="genre")
        GAMInventoryFactory(inventory_type="custom_targeting_key", inventory_id="14", name="mood")  # another tenant's

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).inventory_ids_by_name(
            "custom_targeting_key"
        ) == {"genre": "11", "section": "12"}

    def test_counts_total_each_type_and_status(self, factory_session):
        tenant = TenantFactory()
        for inventory_type, status in [
            ("placement", "ACTIVE"),
            ("placement", "ACTIVE"),
            ("placement", "INACTIVE"),
            ("label", "ACTIVE"),
        ]:
            GAMInventoryFactory(tenant=tenant, inventory_type=inventory_type, status=status)
        GAMInventoryFactory(inventory_type="label", status="ACTIVE")  # another tenant's

        counts = GAMInventoryRepository(factory_session, tenant.tenant_id).counts()

        assert counts.by_type_and_status == {"placement": {"ACTIVE": 2, "INACTIVE": 1}, "label": {"ACTIVE": 1}}
        assert counts.by_type() == {"placement": 3, "label": 1}
        assert counts.total() == 4
        assert counts.total("placement") == 3
        assert counts.total(status="ACTIVE") == 3
        assert counts.total("placement", status="ACTIVE") == 2
        assert counts.total("ad_unit") == 0

    def test_last_synced_at_is_the_latest_sync(self, factory_session):
        tenant = TenantFactory()
        latest = datetime.now(UTC).replace(microsecond=0)
        GAMInventoryFactory(tenant=tenant, last_synced=latest - timedelta(days=1))
        GAMInventoryFactory(tenant=tenant, last_synced=latest)
        GAMInventoryFactory(last_synced=latest + timedelta(days=1))  # another tenant's

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).last_synced_at() == latest
        assert GAMInventoryRepository(factory_session, TenantFactory().tenant_id).last_synced_at() is None

    def test_last_synced_at_narrows_to_one_type(self, factory_session):
        tenant = TenantFactory()
        latest = datetime.now(UTC).replace(microsecond=0)
        GAMInventoryFactory(tenant=tenant, inventory_type="label", last_synced=latest - timedelta(days=1))
        GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", last_synced=latest)
        GAMInventoryFactory(inventory_type="label", last_synced=latest)  # another tenant's
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        assert repo.last_synced_at("label") == latest - timedelta(days=1)
        assert repo.last_synced_at("placement") is None


def _label(inventory_id: str, name: str, *, is_active: bool = True, description: str | None = None) -> Label:
    """One label as discovery reads it from GAM."""
    return Label(
        id=inventory_id,
        name=name,
        description=description,
        is_active=is_active,
        ad_category=None,
        label_type="COMPETITIVE_EXCLUSION",
    )


class TestAncestorsOf:
    """``ancestors_of`` walks the ad unit tree: ``uq_gam_inventory`` lets another type hold an ad unit's GAM id."""

    def test_reads_only_ad_units_under_a_parents_gam_id(self, factory_session):
        tenant = TenantFactory()
        root = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="100", name="Root")
        parent = GAMInventoryFactory(
            tenant=tenant,
            inventory_type="ad_unit",
            inventory_id="200",
            name="Parent",
            inventory_metadata={"parent_id": "100"},
        )
        child = GAMInventoryFactory(
            tenant=tenant,
            inventory_type="ad_unit",
            inventory_id="300",
            name="Child",
            inventory_metadata={"parent_id": "200"},
        )
        # Other types under the same GAM ids as the two ancestors, and another tenant's ad unit.
        GAMInventoryFactory(tenant=tenant, inventory_type="placement", inventory_id="200", name="Placement 200")
        GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="100", name="Label 100")
        GAMInventoryFactory(inventory_type="ad_unit", inventory_id="200", name="Their 200")

        ancestors = GAMInventoryRepository(factory_session, tenant.tenant_id).ancestors_of([child])

        assert [(item.inventory_type, item.name) for item in ancestors] == [
            ("ad_unit", parent.name),
            ("ad_unit", root.name),
        ]


class TestPickerItems:
    """The limit of the inventory picker's read: no scenario seeds the 500 items the route cuts its list at."""

    def test_cuts_the_list_at_the_limit_and_says_so(self, factory_session):
        tenant = TenantFactory()
        for name in ("Charlie", "Alpha", "Bravo"):
            GAMInventoryFactory(tenant=tenant, inventory_type="placement", name=name)
        GAMInventoryFactory(inventory_type="placement", name="Aardvark")  # another tenant's
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        cut = repo.picker_items(("placement",), limit=2)
        whole = repo.picker_items(("placement",))

        assert ([item.name for item in cut.rows], cut.truncated) == (["Alpha", "Bravo"], True)
        assert ([item.name for item in whole.rows], whole.truncated) == (["Alpha", "Bravo", "Charlie"], False)


class TestUpsert:
    """``upsert`` writes one type's discovered items: a held item is updated in place, a new one inserted."""

    def test_updates_a_held_item_in_place_and_inserts_a_new_one(self, factory_session):
        tenant = TenantFactory()
        held = GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="7", name="Old name")
        unit = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="7", name="Unit 7")
        theirs = GAMInventoryFactory(inventory_type="label", inventory_id="7", name="Theirs")  # another tenant's
        held_row_id = held.id
        synced_at = datetime.now(UTC).replace(microsecond=0)
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        repo.upsert(
            "label", [_label("7", "New name", is_active=False, description="renamed"), _label("8", "Fresh")], synced_at
        )

        assert repo.inventory_ids_by_name("label") == {"New name": "7", "Fresh": "8"}
        factory_session.refresh(held)  # by the row id it was seeded with
        assert (held.id, held.name, held.path, held.status, held.last_synced) == (
            held_row_id,
            "New name",
            ["New name"],
            "INACTIVE",
            synced_at,
        )
        assert held.inventory_metadata == {
            "description": "renamed",
            "ad_category": None,
            "label_type": "COMPETITIVE_EXCLUSION",
        }
        # The same GAM id under another type, and another tenant's row, are other items.
        factory_session.refresh(unit)
        factory_session.refresh(theirs)
        assert (unit.name, theirs.name) == ("Unit 7", "Theirs")

    def test_marks_nothing_stale(self, factory_session):
        tenant = TenantFactory()
        long_ago = datetime.now(UTC) - timedelta(days=1)
        absent = GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="9", last_synced=long_ago)

        GAMInventoryRepository(factory_session, tenant.tenant_id).upsert(
            "label", [_label("8", "Fresh")], datetime.now(UTC)
        )

        factory_session.refresh(absent)
        assert absent.status == "ACTIVE"

    def test_writes_nothing_for_no_items(self, factory_session):
        tenant = TenantFactory()
        GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="7", name="Held")
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        repo.upsert("label", [], datetime.now(UTC))

        assert repo.inventory_ids_by_name("label") == {"Held": "7"}


class TestMarkStale:
    """``mark_stale`` marks what a sync did not write: this tenant's, last synced before the sync's grace window, no ad unit."""

    def test_marks_this_tenants_items_synced_before_the_grace_window_and_no_ad_unit(self, factory_session):
        tenant = TenantFactory()
        sync_time = datetime.now(UTC).replace(microsecond=0)
        # The first instant inside the grace window, and the last one before it.
        within = sync_time - STALE_GRACE
        before = within - timedelta(milliseconds=1)
        retired = GAMInventoryFactory(tenant=tenant, inventory_type="placement", last_synced=before)
        synced = GAMInventoryFactory(tenant=tenant, inventory_type="placement", last_synced=within)
        unit = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", last_synced=before)
        theirs = GAMInventoryFactory(inventory_type="placement", last_synced=before)  # another tenant's

        GAMInventoryRepository(factory_session, tenant.tenant_id).mark_stale(sync_time)

        for row in (retired, synced, unit, theirs):
            factory_session.refresh(row)
        assert [row.status for row in (retired, synced, unit, theirs)] == ["STALE", "ACTIVE", "ACTIVE", "ACTIVE"]

    def test_mark_stale_leaves_the_commit_to_its_caller(self, factory_session):
        tenant = TenantFactory()
        cutoff = datetime.now(UTC)
        retired = GAMInventoryFactory(tenant=tenant, inventory_type="label", last_synced=cutoff - timedelta(days=1))

        GAMInventoryRepository(factory_session, tenant.tenant_id).mark_stale(cutoff)
        factory_session.rollback()

        factory_session.refresh(retired)
        assert retired.status == "ACTIVE"


class TestDeleteAll:
    """``delete_all`` deletes what this tenant holds, of every type and status, and no other tenant's."""

    def test_deletes_every_item_of_this_tenant_and_no_other_tenants(self, factory_session):
        tenant = TenantFactory()
        GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit")
        GAMInventoryFactory(tenant=tenant, inventory_type="placement", status="STALE")
        theirs = GAMInventoryFactory(inventory_type="placement")  # another tenant's

        GAMInventoryRepository(factory_session, tenant.tenant_id).delete_all()

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).counts().total() == 0
        assert GAMInventoryRepository(factory_session, theirs.tenant_id).counts().total() == 1

    def test_delete_all_leaves_the_commit_to_its_caller(self, factory_session):
        tenant = TenantFactory()
        GAMInventoryFactory(tenant=tenant, inventory_type="label")

        GAMInventoryRepository(factory_session, tenant.tenant_id).delete_all()
        factory_session.rollback()

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).counts().total() == 1
