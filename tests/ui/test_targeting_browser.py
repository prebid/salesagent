"""The targeting browser of an ad server that carries no AXE keys works without its AXE section (#3018 review).

The page renders its AXE inputs, configuration card and help modal only for an ad server that
carries AXE keys; the mock carries none. The keys list is filled by the page's script from the
JSON route ``/api/tenant/<id>/targeting/all``, and that script also reads the AXE keys. Only a
browser running it shows whether the rest of the page still works once the AXE section is gone.
The page's markup is graded by ``T-ADMIN-ADSETTINGS-051``. The page is opened by an admin of the
tenant, a member and not a super admin.
"""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.ui

ADMIN_EMAIL = "ui-targeting-admin@member.psatest.com"
KEY_NAME = "ui_synced_key"


@pytest.fixture
def mock_seller_with_a_synced_key(server_seeding, server_tenant):
    """A tenant of its own (``server_tenant``) on the mock, with an admin and one synced custom targeting key."""
    from tests.factories import AdapterConfigFactory, GAMInventoryFactory, UserFactory

    with server_seeding():
        tenant = server_tenant("ui_targeting")
        AdapterConfigFactory(tenant=tenant, adapter_type="mock")
        UserFactory(tenant=tenant, email=ADMIN_EMAIL, role="admin")
        GAMInventoryFactory(
            tenant=tenant,
            inventory_type="custom_targeting_key",
            name=KEY_NAME,
            path=[KEY_NAME],
            inventory_metadata={"display_name": KEY_NAME, "type": "FREEFORM"},
        )
        return tenant.tenant_id


def test_the_mock_sellers_targeting_browser_lists_its_keys_with_no_axe_section(
    mock_seller_with_a_synced_key, member_page, base_url
):
    page: Page = member_page(ADMIN_EMAIL, mock_seller_with_a_synced_key)
    page.goto(f"{base_url}/tenant/{mock_seller_with_a_synced_key}/targeting")
    page.wait_for_load_state("networkidle")

    expect(page.locator("#keys-list .list-group-item", has_text=KEY_NAME)).to_be_visible()
    expect(page.locator('[id^="axe"]')).to_have_count(0)
    expect(page.locator("#sync-message")).not_to_have_text("Failed to load targeting data")
    assert page.js_errors == [], f"JS errors on the targeting browser: {page.js_errors}"
