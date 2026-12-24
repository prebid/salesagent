"""Browser coverage for the confirmation a full inventory sync asks for (prebid/salesagent#2598).

Full Reset on the settings page and on the inventory page each start a full inventory sync,
which ends by removing stored inventory that Google Ad Manager no longer returns. Both ask
the operator first, through ``confirmFullInventorySync`` (static/js/inventory_sync.js). What
the sync then does to stored inventory is graded by the BR-ADMIN-INVENTORY-SYNC scenarios;
this grades what only a browser running the page's script can show: no request leaves the
page until the operator confirms.
"""

import pytest
from playwright.sync_api import Dialog, Page, Request, expect

from src.core.operator_errors import GAMNotConnected

pytestmark = pytest.mark.ui

#: The confirmation both Full Reset buttons ask, as static/js/inventory_sync.js states it.
FULL_RESET_CONFIRMATION = (
    "Run a full reset of this tenant's inventory?\n\n"
    "A full reset fetches all inventory from Google Ad Manager, then removes stored items that "
    "Google Ad Manager no longer returns. It can take several minutes. "
    "If it fails, the stored inventory stays as it is."
)


@pytest.fixture
def unconnected_gam_tenant(server_seeding, server_tenant) -> str:
    """A tenant of its own that sells through GAM and stores no network code.

    The sync route refuses it with ``GAMNotConnected`` before it starts a sync, so the test
    sends a real request and no sync runs.
    """
    from tests.factories import AdapterConfigFactory

    with server_seeding():
        tenant = server_tenant("ui_sync", ad_server="google_ad_manager")
        AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager")
        return tenant.tenant_id


@pytest.mark.parametrize(
    ("page_path", "tab", "alert_prefix"),
    [("settings#inventory", None, "❌ Sync failed: "), ("inventory", "#browser-tab", "Sync failed: ")],
    ids=["settings", "inventory-page"],
)
def test_full_reset_posts_only_after_the_operator_confirms(
    authenticated_page: Page, base_url, unconnected_gam_tenant, page_path, tab, alert_prefix
):
    """Cancelling the confirmation sends nothing; accepting it posts one full sync, which the server refuses."""
    page = authenticated_page
    page.goto(f"{base_url}/tenant/{unconnected_gam_tenant}/{page_path}")
    page.wait_for_load_state("networkidle")
    if tab:
        page.locator(tab).click()

    dialogs: list[tuple[str, str]] = []
    confirm_answers = iter([False, True])  # cancel the first confirmation, accept the second

    def answer(dialog: Dialog) -> None:
        dialogs.append((dialog.type, dialog.message))
        if dialog.type == "confirm" and not next(confirm_answers):
            dialog.dismiss()
        else:
            dialog.accept()

    posts: list[object] = []
    sync_url = f"/api/tenant/{unconnected_gam_tenant}/inventory/sync"

    def record_sync_post(request: Request) -> None:
        if request.method == "POST" and request.url.endswith(sync_url):
            posts.append(request.post_data_json)

    page.on("dialog", answer)
    page.on("request", record_sync_post)
    button = page.get_by_role("button", name="Full Reset")

    button.click()  # cancelled
    expect(button).to_be_enabled()
    with page.expect_event("dialog", predicate=lambda dialog: dialog.type == "alert"):
        button.click()  # accepted; the server refuses, and the page shows the refusal

    assert dialogs == [
        ("confirm", FULL_RESET_CONFIRMATION),
        ("confirm", FULL_RESET_CONFIRMATION),
        ("alert", alert_prefix + GAMNotConnected.MESSAGE),
    ]
    assert posts == [{"mode": "full"}]
    assert page.js_errors == []
