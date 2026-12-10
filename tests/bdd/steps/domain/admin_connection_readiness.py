"""Readiness comes from actual returned operator pages, never a service stub."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import _require
from tests.harness.admin_connection_readiness import checklist_counts, checklist_task

if TYPE_CHECKING:
    from tests.harness.admin_connection_readiness import AdminConnectionReadinessEnv


def _env(ctx: dict) -> AdminConnectionReadinessEnv:
    return ctx["env"]


@given(parsers.parse('the operator\'s connection state is "{case}"'))
def given_connection_state(ctx: dict, case: str) -> None:
    _env(ctx).seed_connection(case)


@when("the operator opens the connection checklist and platform tenant list")
def when_readiness_pages(ctx: dict) -> None:
    checklist, listing = _env(ctx).readiness_pages()
    assert checklist.status_code == 200, checklist.status_code
    assert listing.status_code == 200, listing.status_code
    ctx["connection_checklist_page"] = BeautifulSoup(checklist.data, "html.parser")
    ctx["connection_tenant_row"] = _env(ctx).tenant_list_row(listing)


@then(parsers.parse('the ad server task is "{connected}" with guidance "{guidance}"'))
def then_connection_task(ctx: dict, connected: str, guidance: str) -> None:
    task = checklist_task(_require(ctx, "connection_checklist_page"), "⚠️ Ad Server Configuration")
    assert task is not None, "the connection task is absent"
    assert connected in task.get("class", [])
    if guidance != "none":
        assert guidance in task.get_text(" ", strip=True)
    if connected == "incomplete":
        link = task.select_one(".task-action a")
        assert link is not None and str(link.get("href", "")).endswith(
            f"/tenant/{_env(ctx).connection_tenant_id}/settings#adserver"
        )


@then(parsers.parse('the inventory task is "{inventory}"'))
def then_inventory_task(ctx: dict, inventory: str) -> None:
    page = _require(ctx, "connection_checklist_page")
    synced = checklist_task(page, "Inventory Sync")
    task = synced or checklist_task(page, "Inventory Configuration")
    if inventory == "absent":
        assert task is None
    else:
        assert task is not None and inventory in task.get("class", [])
        if synced is not None:
            details = synced.select_one(".task-details")
            assert details is not None
            expected = "2 inventory items synced" if inventory == "complete" else "No inventory synced from ad server"
            assert details.get_text(strip=True) == expected
            if inventory == "complete":
                products = checklist_task(page, "Products")
                assert products is not None and "incomplete" in products.get("class", [])
        if inventory == "incomplete":
            description = task.select_one(".task-description")
            assert description is not None
            assert "Sync ad units and placements" in description.get_text(strip=True)
            link = task.select_one(".task-action a")
            assert link is not None and str(link.get("href", "")).endswith(
                f"/tenant/{_env(ctx).connection_tenant_id}/settings#inventory"
            )


@then("the platform list reports the same connection readiness and completion counts")
def then_readiness_agrees(ctx: dict) -> None:
    page = _require(ctx, "connection_checklist_page")
    task = checklist_task(page, "⚠️ Ad Server Configuration")
    assert task is not None
    row = _require(ctx, "connection_tenant_row")
    badge = row.select_one(".status")
    assert badge is not None
    expected = "✓ Configured" if "complete" in task.get("class", []) else "⚠ Pending"
    assert badge.get_text(strip=True) == expected
    completed, total = checklist_counts(page)
    assert re.search(rf"\b{completed}/{total}\b", row.get_text(" ", strip=True)) is not None


@then("currency and product setup tasks appear only for a ready connection")
def then_connection_dependent_tasks(ctx: dict) -> None:
    page = _require(ctx, "connection_checklist_page")
    connection = checklist_task(page, "⚠️ Ad Server Configuration")
    assert connection is not None
    ready = "complete" in connection.get("class", [])
    for name in ("Currency Configuration", "Products"):
        assert (checklist_task(page, name) is not None) is ready, name


@given(parsers.parse("""an inventory item and a "{status}" sync are stored for the operator's tenant"""))
def given_inventory_sync(ctx: dict, status: str) -> None:
    _env(ctx).seed_inventory_sync(status)


@given("a media buy has a canceled synced order and one ready line item")
def given_synced_order(ctx: dict) -> None:
    ctx["synced_buy_id"] = _env(ctx).seed_synced_order()


@when("the operator opens the tenant settings page")
def when_setup_display(ctx: dict) -> None:
    env = _env(ctx)
    response = env.admin_request(env.connection_tenant_id, "get", "settings")
    assert response.status_code == 200
    ctx["setup_display"] = BeautifulSoup(response.data, "html.parser")


@when("the operator opens the tenant dashboard")
def when_tenant_dashboard(ctx: dict) -> None:
    env = _env(ctx)
    response = env.admin_client(env.connection_tenant_id).request("get", f"/tenant/{env.connection_tenant_id}")
    assert response.status_code == 200
    ctx["tenant_dashboard"] = BeautifulSoup(response.data, "html.parser")


@then(parsers.parse('the settings page selects "{adapter}" and shows "{inventory}" inventory status'))
def then_setup_display(ctx: dict, adapter: str, inventory: str) -> None:
    page = _require(ctx, "setup_display")
    active = page.select_one("[data-active-adapter]")
    assert active is not None
    if adapter == "none":
        assert "No Ad Server Connected" in page.get_text()
    else:
        assert active["data-active-adapter"] == adapter
    text = page.get_text(" ", strip=True)
    assert ("Sync in progress..." in text) == (inventory == "running")
    assert ("Last synced:" in text) == (inventory == "synced")
    assert ("OAuth Token: Configured" in text) == (adapter == "google_ad_manager")


@then(parsers.parse("""that buy's status shows "{status}" synced order details"""))
def then_synced_order_details(ctx: dict, status: str) -> None:
    page = _require(ctx, "tenant_dashboard")
    buy_id = _require(ctx, "synced_buy_id")
    row = next(row for row in page.select("tbody tr") if buy_id in row.get_text(" ", strip=True))
    badge = row.select_one(".buy-status[title]")
    assert badge is not None
    title = badge["title"]
    assert ("GAM: CANCELED (1/1 line items ready)" in title) == (status == "visible")
    assert ("GAM order is canceled" in title) == (status == "visible")
