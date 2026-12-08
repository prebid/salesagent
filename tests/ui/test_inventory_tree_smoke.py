"""
Smoke tests for inventory tree pages.

Verifies that initInventoryTree() is called correctly and pages render
without JS errors. These tests catch function-signature mismatches between
the tree partial and consumer templates.

Requires: running Docker stack with at least one tenant.
The inventory browser case seeds its own selected GAM connection and ad unit.
"""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.ui


@pytest.fixture
def gam_inventory_tenant(server_seeding, server_tenant):
    from tests.factories import AdapterConfigFactory, GAMInventoryFactory

    with server_seeding():
        tenant = server_tenant("ui_inventory", ad_server="mock")
        AdapterConfigFactory(tenant=tenant, adapter_type="gam")
        GAMInventoryFactory(tenant=tenant, inventory_id="smoke-au-001", name="Smoke Inventory Ad Unit")
        return tenant.tenant_id


class TestInventoryPageLoads:
    """All inventory-related pages load without JS errors."""

    def test_inventory_unified_loads(self, authenticated_page: Page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/tenant/default/inventory")
        page.wait_for_load_state("networkidle")

        # Verify we landed on an inventory page (not redirected to login)
        url = page.url
        assert "/login" not in url, f"Redirected to login: {url}"

        # No JS errors
        assert page.js_errors == [], f"JS errors on inventory unified: {page.js_errors}"

    def test_inventory_browser_tree_loads_if_gam(self, authenticated_page: Page, base_url, gam_inventory_tenant):
        """The selected GAM connection exposes the browser and its stored ad unit."""
        page = authenticated_page
        page.goto(f"{base_url}/tenant/{gam_inventory_tenant}/inventory")
        page.wait_for_load_state("networkidle")

        browser_tab = page.locator("#browser-tab")
        browser_tab.click()
        page.wait_for_timeout(500)

        # Tree container should exist and get populated by initInventoryTree
        tree = page.locator("#adUnitTree")
        expect(tree).to_be_visible(timeout=5000)

        tree_content = page.locator(
            "#adUnitTree .inventory-tree-view, #adUnitTree .tree-empty, #adUnitTree .tree-loading"
        )
        expect(tree_content.first).to_be_visible(timeout=5000)
        expect(tree).to_contain_text("Smoke Inventory Ad Unit", timeout=5000)

        assert page.js_errors == [], f"JS errors on browse inventory tab: {page.js_errors}"

    def test_products_page_loads(self, authenticated_page: Page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/tenant/default/products")
        page.wait_for_load_state("networkidle")

        assert page.js_errors == [], f"JS errors on products page: {page.js_errors}"


class TestInventoryPickerTree:
    """Inventory picker modal loads tree via initInventoryTree."""

    def test_add_product_page_loads(self, authenticated_page: Page, base_url, gam_inventory_tenant):
        """The add product page loads without JS errors.

        This page includes the inventory picker component which includes
        the tree partial — verifies no undefined function errors on load.
        """
        page = authenticated_page

        page.goto(f"{base_url}/tenant/{gam_inventory_tenant}/products/add")
        page.wait_for_load_state("networkidle")

        assert page.js_errors == [], f"JS errors on add product page: {page.js_errors}"

    def test_picker_opens_without_js_errors(self, authenticated_page: Page, base_url, gam_inventory_tenant):
        """Open the inventory picker modal and verify no JS errors."""
        page = authenticated_page

        page.goto(f"{base_url}/tenant/{gam_inventory_tenant}/products/add")
        page.wait_for_load_state("networkidle")

        # Open the ad unit picker
        browse_btn = page.locator("text=Browse Ad Units").first

        browse_btn.click()
        page.wait_for_timeout(1000)

        assert page.js_errors == [], f"JS errors on inventory picker: {page.js_errors}"
