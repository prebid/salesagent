"""Integration tests for GAMInventoryRepository against real PostgreSQL.

The subject is a repository contract -- tenant scoping, the row ids the streaming sync
updates in place, the counts the admin inventory views show -- which no wire carries, so
BDD cannot reach it. The last class grades the background sync's full reset, which deletes
what the tenant holds. ``test_gam_inventory_save.py`` grades ``save_discovery``.
"""

from datetime import UTC, datetime, timedelta

import pytest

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

    def test_row_ids_read_one_type_by_gam_id(self, factory_session):
        tenant = TenantFactory()
        first = GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="21")
        second = GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="22")
        GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="21")
        GAMInventoryFactory(inventory_type="label", inventory_id="23")  # another tenant's

        assert GAMInventoryRepository(factory_session, tenant.tenant_id).row_ids("label") == {
            "21": first.id,
            "22": second.id,
        }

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
