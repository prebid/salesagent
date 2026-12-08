"""Admin harness for the two listings of every tenant a deployment holds.

Drives the all-tenants index a super admin lands on (``GET /admin/``, with the filters its form
sends), the tenant management API's list (``GET /api/v1/tenant-management/tenants``) and its
detail of one tenant (``GET /api/v1/tenant-management/tenants/<id>``), on the two admin
transports ``AdminAccountEnv`` provides, and seeds the tenants they show.

Both list every tenant the deployment holds, so this env holds no tenant of its own:
``AdminAccountEnv`` stores one when it is entered, which every listing would show beside the
scenario's. The tenants a scenario seeds are then the deployment's only ones, on both
transports: the in-process database is the scenario's own (``integration_db``), and the e2e
stack's is emptied before each scenario (``_reset_e2e_db`` in tests/bdd/conftest.py).

The contract is stated once, in ``tests/bdd/features/BR-ADMIN-TENANT-LISTINGS.feature``, and
runs on both transports through the ``admin-tenant-listings`` row of ``ENV_ROUTES`` in
tests/bdd/conftest.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, NamedTuple

from tests.factories import (
    AdapterConfigFactory,
    AdvertisingPolicyFactory,
    MediaBuyFactory,
    PrincipalFactory,
    TenantFactory,
)
from tests.factories.mint import mint_id
from tests.harness.admin_accounts import AdminAccountEnv, AdminResponse
from tests.utils.database_helpers import bound_factory_session


class ListedTenant(NamedTuple):
    """A tenant a scenario seeded: the columns the tenant management API lists, as stored."""

    tenant_id: str
    name: str
    subdomain: str
    is_active: bool
    billing_plan: str
    ad_server: str | None
    #: As the scenario wrote it, which is how the API writes a UTC time: ``isoformat()``.
    created_at: str
    has_adapter_config: bool


class AdminTenantListingEnv(AdminAccountEnv):
    """The admin transports of ``AdminAccountEnv``, in a deployment that holds only the tenants a scenario seeds."""

    def __init__(self, *, mode: str = "integration", base_url: str | None = None) -> None:
        super().__init__(mode=mode, base_url=base_url)
        self._listed: dict[str, ListedTenant] = {}
        self._details: dict[str, dict[str, Any]] = {}

    def _setup(self) -> None:
        """Store no tenant: each listing shows every tenant the deployment holds."""

    def seed_listed_tenant(
        self,
        name: str,
        *,
        ad_server: str | None,
        holds_media_buy: bool,
        is_active: bool,
        has_adapter_config: bool,
        created_at: str,
    ) -> None:
        """A tenant named *name*, created at *created_at* (ISO 8601), as the scenario describes it.

        *ad_server* is the ad server the tenant names, ``None`` for none. An adapter
        configuration, when it has one, is for that ad server.
        """
        created = datetime.fromisoformat(created_at)
        updated = created + timedelta(hours=1)
        adapter_created = created + timedelta(hours=2)
        # One word no other seeded tenant shares, so every stored value below is this tenant's alone.
        slug = name.split()[0].lower()
        settings: dict[str, Any] = {
            "enable_axe_signals": False,
            "authorized_emails": [f"ops@{slug}.example"],
            "authorized_domains": [f"{slug}.example"],
            "slack_webhook_url": f"https://hooks.{slug}.example/slack",
            "slack_audit_webhook_url": f"https://hooks.{slug}.example/audit",
            "hitl_webhook_url": f"https://hooks.{slug}.example/hitl",
            "human_review_required": True,
        }
        auto_approve_formats = [f"display_{slug}"]
        # Checks off, so the policy asks for no AI configuration; the advertiser is this tenant's alone.
        policy = AdvertisingPolicyFactory(enabled=False, prohibited_advertisers=[f"rival-of-{slug}.example"])
        gam: dict[str, Any] = (
            {"gam_network_code": f"net-{slug}", "gam_trafficker_id": f"trafficker-{slug}"}
            if ad_server == "google_ad_manager"
            else {}
        )
        with bound_factory_session():
            tenant = TenantFactory(
                tenant_id=mint_id("listed"),
                name=name,
                ad_server=ad_server,
                is_active=is_active,
                created_at=created,
                updated_at=updated,
                billing_contact=f"billing@{slug}.example",
                auto_approve_format_ids=auto_approve_formats,
                advertising_policy=policy,
                **settings,
            )
            if holds_media_buy:
                principal = PrincipalFactory(tenant=tenant, principal_id=mint_id("principal"))
                MediaBuyFactory(tenant=tenant, principal=principal, media_buy_id=mint_id("mb"))
            if has_adapter_config:
                AdapterConfigFactory(
                    tenant=tenant,
                    adapter_type=ad_server,
                    created_at=adapter_created,
                    **gam,
                    **({"gam_refresh_token": f"refresh-{slug}", "gam_manual_approval_required": True} if gam else {}),
                )
            listed = ListedTenant(
                tenant.tenant_id,
                name,
                tenant.subdomain,
                is_active,
                tenant.billing_plan,
                ad_server,
                created_at,
                has_adapter_config,
            )
        self._listed[name] = listed
        detail: dict[str, Any] = {
            **self._summary(listed),
            "billing_contact": f"billing@{slug}.example",
            "updated_at": updated.isoformat(),
            "settings": {
                **settings,
                "auto_approve_formats": auto_approve_formats,
                "advertising_policy": policy.model_dump(mode="json"),
            },
            # The one principal a tenant holds here is the buyer of its media buy.
            "principals_count": 1 if holds_media_buy else 0,
        }
        if has_adapter_config:
            detail["adapter_config"] = {
                "adapter_type": ad_server,
                "created_at": adapter_created.isoformat(),
                **gam,
                **({"has_refresh_token": True, "gam_manual_approval_required": True} if gam else {}),
            }
        self._details[name] = detail

    @staticmethod
    def _summary(tenant: ListedTenant) -> dict[str, Any]:
        """The columns both the list and the detail report of *tenant*, as stored."""
        return {
            "tenant_id": tenant.tenant_id,
            "name": tenant.name,
            "subdomain": tenant.subdomain,
            "is_active": tenant.is_active,
            "billing_plan": tenant.billing_plan,
            "ad_server": tenant.ad_server,
            "created_at": tenant.created_at,
        }

    def get_listed_tenant(self, name: str) -> AdminResponse:
        """GET the tenant management API's detail of the seeded tenant *name*."""
        return self.get_management_api_tenant(self._listed[name].tenant_id)

    def expected_tenant_detail_body(self, name: str) -> dict[str, Any]:
        """Today's body of the tenant management API's detail of the seeded tenant *name*.

        Every value is the one this env stored for it. ``adapter_config`` is there only for a
        tenant seeded with one, and carries the network fields only for Google Ad Manager.
        """
        return self._details[name]

    def expected_tenant_list_body(self, names: list[str]) -> dict[str, Any]:
        """Today's body of the tenant management API's list, naming the seeded tenants *names* in that order."""
        tenants = [self._listed[name] for name in names]
        return {
            "tenants": [
                {**self._summary(tenant), "adapter_configured": tenant.has_adapter_config} for tenant in tenants
            ],
            "count": len(tenants),
        }
