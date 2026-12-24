"""BDD step definitions for BR-ADMIN-INVENTORY-SYNC.

The background inventory sync is started through the route the admin pages post to, on
``AdminAccountEnv``. What it left the tenant holding is read back through the inventory
stats route and the setup checklist page. GAM is the one system stood in for: a token
endpoint that refuses the service account, or a stand-in network whose listings the
scenario names.
"""

from __future__ import annotations

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from tests.bdd.steps.domain.admin_accounts import _env, _require_admin_page
from tests.bdd.steps.domain.admin_unexpected_errors import _other_tenant_id
from tests.bdd.steps.generic._table import rows as table_rows
from tests.harness.admin_signing_keys import checklist_task_details


@given("that tenant holds this synced inventory:")
def given_tenant_holds_inventory(ctx: dict, datatable: list) -> None:
    _env(ctx).seed_gam_inventory(_other_tenant_id(ctx), table_rows(datatable))


@given("that tenant completed an inventory sync a day ago")
def given_tenant_completed_sync(ctx: dict) -> None:
    _env(ctx).seed_completed_inventory_sync(_other_tenant_id(ctx))


@given("Google Ad Manager lists these ad units:")
def given_gam_lists_ad_units(ctx: dict, datatable: list) -> None:
    _env(ctx).serve_gam_listings(table_rows(datatable))


@given("Google Ad Manager lists these custom targeting keys:")
def given_gam_lists_targeting_keys(ctx: dict, datatable: list) -> None:
    _env(ctx).list_gam_targeting_keys(table_rows(datatable))


@given(parsers.parse('Google Ad Manager refuses the placement listing with "{reason}"'))
def given_gam_refuses_placement_listing(ctx: dict, reason: str) -> None:
    _env(ctx).refuse_gam_placement_listing(reason)


@when(parsers.re(r"the settings page starts (?P<sync>a full|an incremental) inventory sync of that tenant"))
def when_settings_page_starts_sync(ctx: dict, sync: str) -> None:
    """POST the sync as the settings page's two buttons do: ``{"mode": ...}`` by fetch()."""
    mode = "full" if sync == "a full" else "incremental"
    path = f"/api/tenant/{_other_tenant_id(ctx)}/inventory/sync"
    ctx["admin_page"] = _env(ctx).fetch("post", path, {"mode": mode})


@then(parsers.parse('the started sync ends "{status}"'))
def then_started_sync_ends(ctx: dict, status: str) -> None:
    """The job the answer names has stopped running, in *status*: read from the sync API once its thread is done."""
    job = _env(ctx).wait_for_sync_to_finish(_require_admin_page(ctx).get_json()["sync_id"])
    assert job["status"] == status, f"Expected the started sync {status!r}, got {job['status']!r}: {job.get('error')!r}"


@then("that tenant's inventory stats are:")
def then_inventory_stats_are(ctx: dict, datatable: list) -> None:
    """Exactly these counts by type and status, and no other: what the inventory stats route answers now."""
    answer = _env(ctx).fetch("get", f"/api/tenant/{_other_tenant_id(ctx)}/inventory-stats")
    assert answer.status_code == 200, f"The inventory stats route answered {answer.status_code}"
    expected: dict[str, dict[str, int]] = {}
    for row in table_rows(datatable):
        expected.setdefault(row["type"], {})[row["status"]] = int(row["count"])
    stats = answer.get_json()["stats"]
    assert stats == expected, f"Expected the tenant to hold {expected!r}, got {stats!r}"


@then("that tenant's GAM targeting key map is:")
def then_targeting_key_map_is(ctx: dict, datatable: list) -> None:
    """Exactly these key names and GAM ids: the map the adapter config holds once the sync is done."""
    expected = {row["name"]: row["id"] for row in table_rows(datatable)}
    stored = _env(ctx).gam_targeting_key_map(_other_tenant_id(ctx))
    assert stored == expected, f"Expected the targeting key map {expected!r}, got {stored!r}"


@then(parsers.parse('that tenant\'s setup checklist shows "{task}" with "{details}"'))
def then_setup_checklist_shows(ctx: dict, task: str, details: str) -> None:
    """The details line of *task* on the setup checklist page, which says whether the task is complete."""
    answer = _env(ctx).fetch("get", f"/tenant/{_other_tenant_id(ctx)}/setup-checklist")
    assert answer.status_code == 200, f"The setup checklist page answered {answer.status_code}"
    shown = checklist_task_details(BeautifulSoup(answer.data, "html.parser"), task)
    assert shown == details, f"Expected {task!r} to read {details!r}, got {shown!r}"
