"""A sync rewrites the inventory a tenant holds in place, and inserts what GAM has added.

Two entry points write ``gam_inventory``: ``_run_sync_thread``, the background sync the
admin UI starts, and ``GAMSyncManager.sync_inventory``, the full sync the sync API runs.
Both write every kind of item through ``GAMInventoryService._write_inventory_batch``. The
only stand-in is Google's SOAP client (``stub_gam_client``), the one patch target
``tests/CLAUDE.md`` allows here: the discovery, the writers and the database are
production's. BDD cannot reach this: the background sync runs on a thread the admin route
starts and answers with nothing but a sync id, and no wire carries what a sync writes.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from src.core.database.models import GAMInventory, Tenant
from src.core.database.repositories.gam_inventory import GAMInventoryRepository
from src.services.background_sync_service import _run_sync_thread
from tests.factories import AdapterConfigFactory, GAMInventoryFactory, SyncJobFactory, TenantFactory
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import SoapObject, build_gam_adapter, stub_gam_client, stub_gam_client_manager

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: What the GAM stand-in holds, by inventory type: the item the tenant already holds, under
#: the name GAM now gives it, and one the tenant has never synced.
_GAM = {
    "ad_unit": [
        SoapObject(id=21, name="Homepage", adUnitCode="homepage"),
        SoapObject(id=22, name="Sports", adUnitCode="sports"),
    ],
    "placement": [
        SoapObject(id=31, name="Top", placementCode="top", status="ACTIVE"),
        SoapObject(id=32, name="Side", placementCode="side", status="ACTIVE"),
    ],
    "label": [
        SoapObject(id=41, name="Brand", isActive=True, types=["COMPETITIVE_EXCLUSION"]),
        SoapObject(id=42, name="Alcohol", isActive=True, types=["COMPETITIVE_EXCLUSION"]),
    ],
    "custom_targeting_key": [
        SoapObject(id=11, name="genre", displayName="Genre", type="PREDEFINED", status="ACTIVE"),
        SoapObject(id=12, name="mood", displayName="Mood", type="PREDEFINED", status="ACTIVE"),
    ],
    "audience_segment": [
        SoapObject(id=51, name="Readers", type="FIRST_PARTY", status="ACTIVE", segmentType="RULE_BASED"),
        SoapObject(id=52, name="Buyers", type="FIRST_PARTY", status="ACTIVE", segmentType="RULE_BASED"),
    ],
}

#: The GAM listing that answers each inventory type: (service, method).
_LISTINGS = {
    "ad_unit": ("InventoryService", "getAdUnitsByStatement"),
    "placement": ("PlacementService", "getPlacementsByStatement"),
    "label": ("LabelService", "getLabelsByStatement"),
    "custom_targeting_key": ("CustomTargetingService", "getCustomTargetingKeysByStatement"),
    "audience_segment": ("AudienceSegmentService", "getAudienceSegmentsByStatement"),
}

#: What a sync of ``_GAM`` leaves the tenant holding: inventory type -> name -> GAM id.
_SYNCED = {kind: {item["name"]: str(item["id"]) for item in items} for kind, items in _GAM.items()}


def _first_page(results: list[SoapObject]):
    """A ``get*ByStatement`` stand-in answering *results* on the first page and none after it."""
    return lambda statement: SoapObject(results=results if statement["query"].endswith("OFFSET 0") else [])


def _serve_gam(client: MagicMock) -> None:
    """Have the GAM stand-in answer every listing with what ``_GAM`` holds of its type."""
    for kind, (service, method) in _LISTINGS.items():
        getattr(client.GetService(service), method).side_effect = _first_page(_GAM[kind])


def _hold_one_of_each(tenant: Tenant) -> dict[str, GAMInventory]:
    """Seed the first item of each type in ``_GAM`` as a row the tenant holds, under an older name."""
    return {
        kind: GAMInventoryFactory(
            tenant=tenant, inventory_type=kind, inventory_id=str(items[0]["id"]), name=f"Old {items[0]['name']}"
        )
        for kind, items in _GAM.items()
    }


def _held_ids(session, tenant_id: str) -> dict[str, dict[str, str]]:
    """What the tenant holds after a sync: inventory type -> name -> GAM id."""
    repo = GAMInventoryRepository(session, tenant_id)
    return {kind: repo.inventory_ids_by_name(kind) for kind in _GAM}


def _assert_renamed_in_place(session, held: dict[str, GAMInventory]) -> None:
    """Each row the tenant held is the row it was, under the name GAM now gives the item."""
    for kind, row in held.items():
        session.refresh(row)  # by the row id it was seeded with: a row written again would be gone
        assert row.name == _GAM[kind][0]["name"]


def test_incremental_sync_updates_every_held_item_in_place_and_maps_every_synced_key(factory_session):
    tenant = TenantFactory()
    config = AdapterConfigFactory(
        tenant=tenant,
        adapter_type="google_ad_manager",
        gam_network_code="123456",
        gam_refresh_token="test_refresh_token",
        custom_targeting_keys={"Old genre": "11"},
    )
    # A completed sync keeps the run incremental: a full one deletes the held rows first.
    SyncJobFactory(tenant=tenant, status="completed", started_at=datetime.now(UTC) - timedelta(days=1))
    job = SyncJobFactory(tenant=tenant)
    held = _hold_one_of_each(tenant)
    client = stub_gam_client()
    _serve_gam(client)

    with patch(GAM_CLIENT_PATCH["gam_client"], return_value=client):
        _run_sync_thread(tenant.tenant_id, job.sync_id, "incremental", None, None, None)

    factory_session.refresh(job)
    assert (job.status, job.error_message) == ("completed", None)
    assert _held_ids(factory_session, tenant.tenant_id) == _SYNCED
    _assert_renamed_in_place(factory_session, held)
    factory_session.refresh(config)
    assert config.custom_targeting_keys == _SYNCED["custom_targeting_key"]


def test_full_sync_writes_every_kind_with_its_targeting_values_and_marks_what_gam_no_longer_returns(factory_session):
    tenant = TenantFactory()
    AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager", gam_network_code="123456")
    held = _hold_one_of_each(tenant)
    held_value = GAMInventoryFactory(
        tenant=tenant, inventory_type="custom_targeting_value", inventory_id="61", name="Old rock"
    )
    long_ago = datetime.now(UTC) - timedelta(days=1)
    retired = GAMInventoryFactory(tenant=tenant, inventory_type="placement", inventory_id="39", last_synced=long_ago)
    retired_unit = GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="29", last_synced=long_ago)
    theirs = GAMInventoryFactory(
        inventory_type="placement", inventory_id="39", last_synced=long_ago
    )  # another tenant's
    client_manager = stub_gam_client_manager()
    client = client_manager.get_client()
    _serve_gam(client)
    genre_values = [
        SoapObject(id=61, customTargetingKeyId=11, name="rock", displayName="Rock", matchType="EXACT", status="ACTIVE"),
        SoapObject(id=62, customTargetingKeyId=11, name="pop", displayName="Pop", matchType="EXACT", status="ACTIVE"),
    ]
    client.GetService("CustomTargetingService").getCustomTargetingValuesByStatement.side_effect = lambda statement: (
        _first_page(genre_values if statement["values"][0]["value"]["value"] == 11 else [])(statement)
    )
    sync_manager = build_gam_adapter(client_manager, tenant_id=tenant.tenant_id).sync_manager

    result = sync_manager.sync_inventory(factory_session, force=True, fetch_custom_targeting_values=True)

    assert result["status"] == "completed"
    for row in (retired, retired_unit, theirs):
        factory_session.refresh(row)
    # What GAM no longer returns goes stale, except an ad unit, and no other tenant's row is touched.
    assert [row.status for row in (retired, retired_unit, theirs)] == ["STALE", "ACTIVE", "ACTIVE"]
    repo = GAMInventoryRepository(factory_session, tenant.tenant_id)
    assert repo.inventory_ids_by_name("custom_targeting_value") == {"rock": "61", "pop": "62"}
    factory_session.refresh(held_value)
    assert (held_value.name, held_value.path, held_value.status) == ("rock", ["Genre", "Rock"], "ACTIVE")
    assert held_value.inventory_metadata == {
        "custom_targeting_key_id": "11",
        "display_name": "Rock",
        "match_type": "EXACT",
        "key_name": "genre",
        "key_display_name": "Genre",
    }
    # Every type holds what GAM holds, plus the two retired rows the sync keeps.
    assert _held_ids(factory_session, tenant.tenant_id) == {
        **_SYNCED,
        "placement": {**_SYNCED["placement"], retired.name: "39"},
        "ad_unit": {**_SYNCED["ad_unit"], retired_unit.name: "29"},
    }
    _assert_renamed_in_place(factory_session, held)
