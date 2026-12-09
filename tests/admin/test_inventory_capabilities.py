"""The inventory page renders the selected connection's available operations."""

from dataclasses import replace

import pytest
from bs4 import BeautifulSoup

from src.adapters import get_adapter_class
from src.core.operator_errors import GENERIC_OPERATOR_MESSAGE, logged_failure_pattern
from tests.factories import AdapterConfigFactory, InventoryProfileFactory, TenantFactory
from tests.helpers.admin_session import admin_auth_session

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


@pytest.fixture
def inventory_seller(factory_session):
    def create(adapter_type="google_ad_manager", *, legacy_adapter="google_ad_manager"):
        tenant = TenantFactory(ad_server=legacy_adapter)
        if adapter_type is not None:
            AdapterConfigFactory(tenant=tenant, adapter_type=adapter_type, gam_network_code="123456")
        return tenant

    return create


@pytest.fixture
def inventory_page(admin_client):
    def visit(tenant_id, *, script_root=""):
        admin_auth_session(admin_client, tenant_id)
        response = admin_client.get(f"/tenant/{tenant_id}/inventory", environ_overrides={"SCRIPT_NAME": script_root})
        assert response.status_code == 200
        return BeautifulSoup(response.data, "html.parser")

    return visit


@pytest.mark.parametrize(
    ("adapter_type", "legacy_adapter", "available"),
    (
        ("google_ad_manager", "kevel", True),
        ("gam", "mock", True),
        ("mock", "google_ad_manager", False),
        ("kevel", "google_ad_manager", False),
        ("triton", "google_ad_manager", False),
        ("triton_digital", "google_ad_manager", False),
        (None, "google_ad_manager", False),
        ("unregistered", "google_ad_manager", False),
        ("broadstreet", "google_ad_manager", True),
        ("creative_engine", "google_ad_manager", False),
    ),
)
def test_inventory_controls_follow_the_connection_row(
    inventory_seller, inventory_page, adapter_type, legacy_adapter, available
):
    tenant = inventory_seller(adapter_type, legacy_adapter=legacy_adapter)

    page = inventory_page(tenant.tenant_id)

    assert page.select_one("#publishers-tab") is not None
    assert page.select_one("#publishers-pane") is not None
    for selector in ("#profiles-tab", "#profiles-pane", "#browser-tab", "#browser-pane", "#syncBtn"):
        assert (page.select_one(selector) is not None) is available, selector


@pytest.mark.parametrize(("profiles", "sync"), ((True, False), (False, True), (False, False)))
def test_inventory_operations_have_independent_controls(inventory_seller, inventory_page, monkeypatch, profiles, sync):
    adapter_class = get_adapter_class("gam")
    monkeypatch.setattr(
        adapter_class,
        "capabilities",
        replace(adapter_class.capabilities, supports_inventory_profiles=profiles, supports_inventory_sync=sync),
    )
    tenant = inventory_seller()

    page = inventory_page(tenant.tenant_id)

    assert page.select_one("#publishers-tab") is not None
    for selector in ("#profiles-tab", "#profiles-pane"):
        assert (page.select_one(selector) is not None) is profiles, selector
    for selector in ("#browser-tab", "#browser-pane", "#syncBtn"):
        assert (page.select_one(selector) is not None) is sync, selector
    assert (page.select_one("#createFromSelectionBtn") is not None) is (profiles and sync)


def test_gam_inventory_controls_reach_existing_profile_and_sync_operations(
    inventory_seller, inventory_page, admin_client
):
    from tests.harness.admin_accounts import AdminAccountEnv
    from tests.helpers.gam_credentials import service_account_json

    tenant = inventory_seller()
    profile = InventoryProfileFactory(tenant=tenant, name="Operator inventory profile")
    tenant_id = tenant.tenant_id
    profile_id = profile.profile_id
    with AdminAccountEnv(tenant_id=tenant_id) as env:
        token_endpoint = env.gam_token_endpoint()
        env.onboard_gam(service_account_json=service_account_json(token_uri=token_endpoint.url))
        page = inventory_page(tenant_id)
        assert page.select_one("#profiles-tab") is not None
        assert page.select_one("#syncBtn") is not None

        profiles = admin_client.get(f"/tenant/{tenant_id}/inventory-profiles/api/list")
        assert profiles.status_code == 200
        assert profiles.json["total"] == 1
        assert profiles.json["profiles"][0]["profile_id"] == profile_id
        assert profiles.json["profiles"][0]["name"] == "Operator inventory profile"

        sync = admin_client.post(f"/api/tenant/{tenant_id}/inventory/sync", json={})
        assert sync.status_code == 202
        job = env.wait_for_sync_to_finish(sync.json["sync_id"])
        assert job["status"] == "failed"
        assert token_endpoint.request_bodies()


def test_inventory_controls_preserve_reverse_proxy_urls(inventory_seller, inventory_page):
    tenant = inventory_seller()

    page = inventory_page(tenant.tenant_id, script_root="/seller")

    assert page.select_one('.breadcrumb a[href="/seller/"]') is not None
    assert page.select_one(f'.breadcrumb a[href="/seller/tenant/{tenant.tenant_id}/settings"]') is not None
    scripts = "\n".join(script.get_text() for script in page.find_all("script"))
    assert 'window.scriptRoot = "/seller"' in scripts


def test_inventory_missing_tenant_is_not_found(factory_session, admin_client):
    admin_auth_session(admin_client, "missing-inventory-tenant")

    response = admin_client.get("/tenant/missing-inventory-tenant/inventory")

    assert response.status_code == 404


def test_inventory_does_not_hide_connection_query_errors(inventory_seller, admin_client, mocker):
    tenant = inventory_seller()
    admin_auth_session(admin_client, tenant.tenant_id)
    mocker.patch(
        "src.core.database.repositories.adapter_config.AdapterConfigRepository.find_by_tenant",
        side_effect=RuntimeError("connection query failed"),
    )

    response = admin_client.get(f"/tenant/{tenant.tenant_id}/inventory", headers={"Accept": "application/json"})

    assert response.status_code == 500
    assert response.json["success"] is False
    assert logged_failure_pattern(GENERIC_OPERATOR_MESSAGE).fullmatch(response.json["error"])
    assert "connection query failed" not in response.get_data(as_text=True)
