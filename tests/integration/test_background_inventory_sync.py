"""A sync rewrites the inventory a tenant holds in place, and inserts what GAM has added.

Two entry points write ``gam_inventory``: ``_run_sync_thread``, the background sync the
admin UI starts, and ``GAMSyncManager.sync_inventory``, the full sync the sync API runs.
Both write through ``GAMInventoryRepository``: the background sync one type at a time
(``upsert``), the full sync a whole discovery (``save_discovery``). The background sync in
``full`` mode first deletes what the tenant holds; in ``incremental`` mode it marks nothing
stale, and its summary reports what the tenant holds beside what the run synced. An
incremental run with no completed sync to start from runs as a full one. A run records its
progress on its job as it goes, and one that fails ends its job ``failed`` and keeps what it
wrote before the failure. The only stand-in
is Google's SOAP client (``stub_gam_client``), the one patch target ``tests/CLAUDE.md``
allows here: the discovery, the repository and the database are production's. BDD cannot
reach this: the background sync runs on a thread the admin route starts and answers with
nothing but a sync id, and no wire carries what a sync writes.
"""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from src.core.database.models import GAMInventory, SyncJob, Tenant
from src.core.database.repositories.gam_inventory import GAMInventoryRepository
from src.core.operator_errors import logged_failure_pattern
from src.services.background_sync_service import _run_sync_thread
from tests.factories import AdapterConfigFactory, GAMInventoryFactory, SyncJobFactory, TenantFactory
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import (
    SoapObject,
    build_gam_adapter,
    gam_fault,
    stub_gam_client,
    stub_gam_client_manager,
)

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


def _gam_tenant(**adapter_config) -> Tenant:
    """A tenant whose adapter is a GAM network the background sync can sign in to."""
    tenant = TenantFactory()
    AdapterConfigFactory(
        tenant=tenant,
        adapter_type="google_ad_manager",
        gam_network_code="123456",
        gam_refresh_token="test_refresh_token",
        **adapter_config,
    )
    return tenant


def _completed_a_day_ago(tenant: Tenant) -> SyncJob:
    """A completed inventory sync of *tenant*: what keeps its next background sync incremental."""
    return SyncJobFactory(tenant=tenant, status="completed", started_at=datetime.now(UTC) - timedelta(days=1))


def _gam_client() -> MagicMock:
    """A GAM stand-in that answers every listing with what ``_GAM`` holds of its type."""
    client = stub_gam_client()
    _serve_gam(client)
    return client


def _run_job(session, tenant: Tenant, mode: str, client: MagicMock) -> SyncJob:
    """Run the background sync for *tenant* in *mode* against *client*; the job, as the run left it."""
    job = SyncJobFactory(tenant=tenant)

    with patch(GAM_CLIENT_PATCH["gam_client"], return_value=client):
        _run_sync_thread(tenant.tenant_id, job.sync_id, mode, None, None, None)

    session.refresh(job)
    return job


def _run_background_sync(session, tenant: Tenant, mode: str) -> dict:
    """Run the background sync of ``_GAM`` for *tenant* in *mode*; the summary its completed job records."""
    job = _run_job(session, tenant, mode, _gam_client())
    assert (job.status, job.error_message) == ("completed", None)
    return json.loads(job.summary)


def _assert_failed(job: SyncJob) -> None:
    """*job* ended ``failed``, under the fixed text a failed inventory sync records."""
    assert job.status == "failed"
    assert logged_failure_pattern(f"Inventory sync {job.sync_id} failed").fullmatch(job.error_message)


#: The summary keys that count items, by the inventory type each counts.
_SUMMARY_KEYS = {
    "ad_unit": "ad_units",
    "placement": "placements",
    "label": "labels",
    "custom_targeting_key": "custom_targeting",
    "audience_segment": "audience_segments",
}


def test_incremental_sync_updates_every_held_item_in_place_and_maps_every_synced_key(factory_session):
    tenant = _gam_tenant(custom_targeting_keys={"Old genre": "11"})
    # A completed sync keeps the run incremental: a full one deletes the held rows first.
    _completed_a_day_ago(tenant)
    held = _hold_one_of_each(tenant)

    _run_background_sync(factory_session, tenant, "incremental")

    assert _held_ids(factory_session, tenant.tenant_id) == _SYNCED
    _assert_renamed_in_place(factory_session, held)
    config = tenant.adapter_config
    factory_session.refresh(config)
    assert config.custom_targeting_keys == _SYNCED["custom_targeting_key"]


def test_incremental_sync_reports_what_it_synced_beside_everything_the_tenant_holds(factory_session):
    tenant = _gam_tenant()
    _completed_a_day_ago(tenant)
    # Held items GAM does not return this time: each counts in its type's total, whatever its status.
    GAMInventoryFactory(tenant=tenant, inventory_type="label", inventory_id="49", status="STALE")
    GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="29", status="ARCHIVED")
    GAMInventoryFactory(
        tenant=tenant, inventory_type="custom_targeting_value", inventory_id="69"
    )  # no summary counts it
    GAMInventoryFactory(inventory_type="placement", inventory_id="39")  # another tenant's

    summary = _run_background_sync(factory_session, tenant, "incremental")

    assert summary["mode"] == "incremental"
    assert {kind: summary[key] for kind, key in _SUMMARY_KEYS.items()} == {
        "ad_unit": {"synced": 2, "total": 3},
        "placement": {"synced": 2, "total": 2},
        "label": {"synced": 2, "total": 3},
        "custom_targeting_key": {"synced": 2, "total_keys": 2, "note": "Values lazy loaded on demand"},
        "audience_segment": {"synced": 2, "total": 2},
    }


def test_incremental_sync_leaves_what_gam_did_not_return_as_it_was(factory_session):
    tenant = _gam_tenant()
    _completed_a_day_ago(tenant)
    long_ago = datetime.now(UTC) - timedelta(days=2)
    # GAM returns neither this time. An incremental run fetches only what changed, so neither is retired.
    unchanged = GAMInventoryFactory(tenant=tenant, inventory_type="placement", inventory_id="39", last_synced=long_ago)
    unchanged_label = GAMInventoryFactory(
        tenant=tenant, inventory_type="label", inventory_id="49", last_synced=long_ago
    )

    summary = _run_background_sync(factory_session, tenant, "incremental")

    assert summary["mode"] == "incremental"
    for row in (unchanged, unchanged_label):
        factory_session.refresh(row)
    assert [(row.status, row.last_synced) for row in (unchanged, unchanged_label)] == [("ACTIVE", long_ago)] * 2


def test_incremental_sync_with_no_completed_sync_to_start_from_runs_as_a_full_one(factory_session):
    tenant = _gam_tenant()
    # The tenant's only earlier inventory sync failed, so there is no sync time to fetch changes since.
    SyncJobFactory(tenant=tenant, status="failed", started_at=datetime.now(UTC) - timedelta(days=1))
    GAMInventoryFactory(tenant=tenant, inventory_type="placement", inventory_id="39")  # GAM no longer returns it

    summary = _run_background_sync(factory_session, tenant, "incremental")

    assert summary["mode"] == "full"
    # A full run resets what the tenant held, so the row GAM no longer returns is gone.
    assert _held_ids(factory_session, tenant.tenant_id) == _SYNCED


def test_background_full_sync_deletes_what_the_tenant_held_and_no_other_tenants_rows(factory_session):
    tenant = _gam_tenant()
    _hold_one_of_each(tenant)
    # What GAM no longer returns: a full reset deletes it, where an upsert would keep it.
    GAMInventoryFactory(tenant=tenant, inventory_type="placement", inventory_id="39")
    GAMInventoryFactory(tenant=tenant, inventory_type="custom_targeting_value", inventory_id="69")
    theirs = GAMInventoryFactory(inventory_type="placement", inventory_id="39")  # another tenant's

    job = _run_job(factory_session, tenant, "full", _gam_client())

    assert (job.status, job.error_message) == ("completed", None)
    assert json.loads(job.summary)["mode"] == "full"
    # The last progress the run recorded: every write the assertions below read was made
    # beside a progress write, each in a unit of work of its own.
    assert job.progress == {
        "phase": "Marking Stale Inventory",
        "phase_num": 7,
        "total_phases": 7,
        "count": 0,
        "mode": "full",
    }
    held = GAMInventoryRepository(factory_session, tenant.tenant_id)
    assert _held_ids(factory_session, tenant.tenant_id) == _SYNCED
    assert held.counts().by_type() == dict.fromkeys(_GAM, 2)
    assert GAMInventoryRepository(factory_session, theirs.tenant_id).inventory_ids_by_name("placement") == {
        theirs.name: "39"
    }


def test_full_sync_that_fails_on_its_second_type_keeps_the_reset_and_the_first_type_it_wrote(factory_session):
    tenant = _gam_tenant()
    _hold_one_of_each(tenant)
    client = _gam_client()
    client.GetService("PlacementService").getPlacementsByStatement.side_effect = gam_fault(
        "PermissionError.PERMISSION_DENIED"
    )

    job = _run_job(factory_session, tenant, "full", client)

    _assert_failed(job)
    # A sync is not one transaction: the reset and the ad units were committed before the
    # failure, and nothing is left of the other types the tenant held.
    assert _held_ids(factory_session, tenant.tenant_id) == {**dict.fromkeys(_GAM, {}), "ad_unit": _SYNCED["ad_unit"]}


def test_sync_whose_targeting_key_map_update_fails_ends_failed_and_writes_no_later_type(factory_session):
    tenant = _gam_tenant()
    _completed_a_day_ago(tenant)
    client = _gam_client()
    removed_while_gam_is_read = [tenant.adapter_config]

    def list_keys(statement):
        # An operator removes the tenant's adapter config while the sync reads its targeting
        # keys from GAM, so the key map the sync writes next has no row to go to.
        while removed_while_gam_is_read:
            factory_session.delete(removed_while_gam_is_read.pop())
            factory_session.commit()
        return _first_page(_GAM["custom_targeting_key"])(statement)

    client.GetService("CustomTargetingService").getCustomTargetingKeysByStatement.side_effect = list_keys

    job = _run_job(factory_session, tenant, "incremental", client)

    _assert_failed(job)
    # The types written before the map are held; audience segments come after it and were never written.
    assert _held_ids(factory_session, tenant.tenant_id) == {**_SYNCED, "audience_segment": {}}


def test_full_sync_writes_every_kind_with_its_targeting_values_and_marks_what_gam_no_longer_returns(factory_session):
    tenant = _gam_tenant()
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

    result = sync_manager.sync_inventory(force=True, fetch_custom_targeting_values=True)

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
