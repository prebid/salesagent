"""Integration tests for GAMInventoryRepository against real PostgreSQL.

The subject is a repository contract -- tenant scoping, the key a sync writes a synced
item by, the counts the admin inventory views show -- which no wire carries, so BDD
cannot reach it. The last three classes grade what the sync builds on that key: a re-sync
updates the items it already holds instead of inserting them again, a full sync marks
what GAM no longer returns, and the background sync's full reset deletes what the tenant holds.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect

from src.core.database.models import GAMInventory
from src.core.database.repositories.gam_inventory import GAMInventoryRepository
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


def _label_row(
    inventory_id: str,
    name: str,
    *,
    status: str = "ACTIVE",
    description: str | None = None,
    synced_at: datetime | None = None,
) -> GAMInventory:
    """The row a sync builds for one label, through the repository's own factory."""
    return GAMInventoryRepository.build_row(
        inventory_type="label",
        inventory_id=inventory_id,
        name=name,
        path=[name],
        status=status,
        inventory_metadata={"description": description, "ad_category": None, "label_type": "COMPETITIVE_EXCLUSION"},
        last_synced=synced_at or datetime.now(UTC),
    )


class TestResyncUpdatesWhatItHolds:
    """``upsert`` writes on ``uq_gam_inventory``, so an item the tenant holds is updated in place."""

    def test_upsert_updates_a_held_item_in_place_and_inserts_a_new_one(self, factory_session):
        tenant = TenantFactory()
        held = GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="7", name="Old name")
        unit = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="7", name="Unit 7")
        theirs = GAMInventoryFactory(inventory_type="label", inventory_id="7", name="Theirs")  # another tenant's
        held_updated_at = held.updated_at
        synced_at = datetime.now(UTC).replace(microsecond=0)
        rows = [
            _label_row("7", "New name", status="INACTIVE", description="renamed", synced_at=synced_at),
            _label_row("8", "Fresh", synced_at=synced_at),
        ]
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        repo.upsert(rows)

        assert repo.inventory_ids_by_name("label") == {"New name": "7", "Fresh": "8"}
        factory_session.refresh(held)  # by the row id it was seeded with
        assert (held.name, held.path, held.status, held.last_synced) == (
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
        assert held.updated_at > held_updated_at
        factory_session.refresh(unit)
        factory_session.refresh(theirs)
        assert (unit.name, theirs.name) == ("Unit 7", "Theirs")
        # The built rows carried the columns and never joined the session.
        assert all(inspect(row).transient for row in rows)

    def test_upsert_leaves_the_commit_to_its_caller(self, factory_session):
        tenant = TenantFactory()
        GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="7", name="Old name")
        repo = GAMInventoryRepository(factory_session, tenant.tenant_id)

        repo.upsert([_label_row("7", "New name"), _label_row("8", "Fresh")])
        factory_session.rollback()

        assert repo.inventory_ids_by_name("label") == {"Old name": "7"}

    def test_upsert_writes_every_row_to_its_own_tenant(self, factory_session):
        tenant, other = TenantFactory(), TenantFactory()
        row = _label_row("9", "Nine")
        row.tenant_id = other.tenant_id  # a row that names another tenant is still written to the repository's

        GAMInventoryRepository(factory_session, tenant.tenant_id).upsert([row])

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).inventory_ids_by_name("label") == {"Nine": "9"}
        assert GAMInventoryRepository(factory_session, other.tenant_id).inventory_ids_by_name("label") == {}


class TestMarkStale:
    """``mark_stale`` marks what a full sync did not return: this tenant's, synced before the cutoff, no ad unit."""

    def test_marks_this_tenants_items_synced_before_the_cutoff_and_no_ad_unit(self, factory_session):
        tenant = TenantFactory()
        cutoff = datetime.now(UTC).replace(microsecond=0)
        before, at = cutoff - timedelta(seconds=1), cutoff
        retired = GAMInventoryFactory(tenant=tenant, inventory_type="placement", last_synced=before)
        synced = GAMInventoryFactory(tenant=tenant, inventory_type="placement", last_synced=at)
        unit = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", last_synced=before)
        theirs = GAMInventoryFactory(inventory_type="placement", last_synced=before)  # another tenant's

        GAMInventoryRepository(factory_session, tenant.tenant_id).mark_stale(cutoff)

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
