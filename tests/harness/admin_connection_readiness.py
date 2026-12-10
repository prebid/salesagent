"""Persist actual connection inputs and read the operator's two readiness pages."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from tests.harness._base import BareIntegrationEnv
from tests.harness.admin_client import AdminOperatorMixin, AdminResponse


class AdminConnectionReadinessEnv(AdminOperatorMixin, BareIntegrationEnv):
    """The checklist and platform list use the same real rows on either admin leg."""

    def serve_many_tenants(self) -> None:
        """State the real multi-tenant deployment input already set on the live stack."""
        if not self.is_e2e:
            from pytest import MonkeyPatch

            from tests.helpers.settings_injection import inject_runtime

            settings = MonkeyPatch()
            self._guard("deployment_settings", settings.undo)
            inject_runtime(settings, adcp_multi_tenant=True)

    def seed_connection(self, case: str) -> None:
        from tests.factories import AdapterConfigFactory, GAMInventoryFactory
        from tests.factories.mint import mint_id

        cases: dict[str, tuple[str | None, str | None, dict[str, Any]]] = {
            "missing connection": (None, "google_ad_manager", {}),
            "unknown connection": ("unregistered", "mock", {}),
            "excluded connection": ("creative_engine", "mock", {}),
            "configured Mock": ("mock", "google_ad_manager", {}),
            "configured GAM alias": (
                "gam",
                "mock",
                {"gam_network_code": "123456", "_gam_refresh_token": "opaque-stored-oauth"},
            ),
            "configured GAM service account": (
                "google_ad_manager",
                "mock",
                {
                    "gam_network_code": "123456",
                    "gam_auth_method": "service_account",
                    "_gam_service_account_json": "opaque-stored-service-account",
                },
            ),
            "GAM without network": (
                "google_ad_manager",
                "google_ad_manager",
                {"_gam_refresh_token": "opaque-stored-oauth"},
            ),
            "GAM without authentication": ("google_ad_manager", "google_ad_manager", {"gam_network_code": "123456"}),
            "GAM OAuth fallback": (
                "gam",
                "mock",
                {
                    "gam_network_code": "123456",
                    "gam_auth_method": "service_account",
                    "_gam_refresh_token": "opaque-stored-oauth",
                },
            ),
            "configured Kevel": (
                "kevel",
                "google_ad_manager",
                {"kevel_network_id": "123", "kevel_api_key": "synthetic-kevel-key"},
            ),
            "Kevel without credentials": ("kevel", "kevel", {}),
            "Triton connector": (
                "triton",
                "mock",
                {"triton_station_id": "station-123", "triton_api_key": "synthetic-triton-key"},
            ),
            "Triton alias connector": (
                "triton_digital",
                "google_ad_manager",
                {"triton_station_id": "station-123", "triton_api_key": "synthetic-triton-key"},
            ),
            "configured Broadstreet": (
                "broadstreet",
                "google_ad_manager",
                {"config_json": {"network_id": "network-123", "api_key": "synthetic-broadstreet-key"}},
            ),
            "Broadstreet without network": (
                "broadstreet",
                "mock",
                {"config_json": {"api_key": "synthetic-broadstreet-key"}},
            ),
            "Broadstreet without credentials": ("broadstreet", "mock", {"config_json": {"network_id": "network-123"}}),
            "GAM with inventory": (
                "google_ad_manager",
                "mock",
                {"gam_network_code": "123456", "_gam_refresh_token": "opaque-stored-oauth"},
            ),
        }
        key, legacy_key, overrides = cases[case]
        # The live env seeds its buyer's default Mock row on entry. The super admin
        # manages a separate tenant so a missing connection really has no row.
        self.connection_tenant_id = mint_id("connection")
        tenant = self.ensure_tenant(self.connection_tenant_id, ad_server=legacy_key, name="Readiness operator tenant")
        if key is not None:
            AdapterConfigFactory(tenant=tenant, adapter_type=key, **overrides)
        if case == "GAM with inventory":
            GAMInventoryFactory.create_batch(2, tenant=tenant)
        self._commit_factory_data()

    def seed_inventory_sync(self, status: str) -> None:
        from tests.factories import GAMInventoryFactory, SyncJobFactory
        from tests.factories.mint import mint_id

        tenant = self.ensure_tenant(self.connection_tenant_id)
        GAMInventoryFactory(tenant=tenant)
        SyncJobFactory(tenant=tenant, sync_id=mint_id("sync"), status=status)

    def seed_synced_order(self) -> str:
        from tests.factories import GAMLineItemFactory, GAMOrderFactory, MediaBuyFactory, PrincipalFactory
        from tests.factories.mint import mint_id

        tenant = self.ensure_tenant(self.connection_tenant_id)
        buy_id = mint_id("order")
        principal = PrincipalFactory(tenant=tenant, principal_id=mint_id("principal"))
        MediaBuyFactory(tenant=tenant, principal=principal, media_buy_id=buy_id, status="draft")
        GAMOrderFactory(tenant=tenant, order_id=buy_id, status="CANCELED")
        GAMLineItemFactory(tenant=tenant, order_id=buy_id, line_item_id=mint_id("line"), status="READY")
        return buy_id

    def readiness_pages(self) -> tuple[AdminResponse, AdminResponse]:
        """The per-tenant checklist and platform list, both actual HTTP responses."""
        checklist = self.admin_request(self.connection_tenant_id, "get", "setup-checklist")
        listing = self.admin_client(self.connection_tenant_id).request("get", "/admin/")
        return checklist, listing

    def tenant_list_row(self, response: AdminResponse) -> Tag:
        page = BeautifulSoup(response.data, "html.parser")
        for row in page.select("tbody tr"):
            if any(
                urlsplit(str(link.get("href", ""))).path.rstrip("/").endswith(f"/tenant/{self.connection_tenant_id}")
                for link in row.find_all("a")
            ):
                return row
        raise AssertionError(f"the platform list has no row for {self.connection_tenant_id}")


def checklist_task(page: BeautifulSoup, name: str) -> Tag | None:
    """A task in the returned HTML, rather than a recomputed service result."""
    for task in page.select(".task-item"):
        title = task.select_one(".task-name")
        if title is not None and title.get_text(strip=True) == name:
            return task
    return None


def checklist_counts(page: BeautifulSoup) -> tuple[int, int]:
    header = page.select_one(".checklist-header")
    assert header is not None, "no setup checklist was rendered"
    counts = re.search(r"(\d+) of (\d+) tasks complete", header.get_text(" ", strip=True))
    assert counts is not None, "the checklist did not render completion counts"
    return int(counts[1]), int(counts[2])
