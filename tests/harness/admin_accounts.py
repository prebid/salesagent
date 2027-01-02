"""Admin account management harness for BDD tests.

Provides two transports for admin account management BDD scenarios:
- **integration**: Flask test_client (in-process, no Docker)
- **e2e**: requests.Session against the live stack (full deployment)

The transport and, for e2e, the server address are TOLD to this env by its
caller — they are never inferred from the environment. The
BDD parametrization picks the transport at collection time and the ``e2e_stack``
fixture supplies the address; both arrive as arguments.

"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, NamedTuple

from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.core.adapter_factory import edited_settings
from src.core.database.database_session import get_db_session
from src.core.database.models import Account, MediaBuy, Product, Tenant
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from tests.harness._mixins import AdServerRecordMixin
from tests.harness._realize import e2e_unsupported, realize_e2e
from tests.harness.admin_client import AdminClient, AdminResponse, request_product_archival, request_product_deletion
from tests.helpers.admin_session import admin_session_payload, member_session_payload
from tests.utils.database_helpers import bind_factories_to_session, create_tenant_with_timestamps
from tests.utils.tenant_setup import seed_ad_server_record


class AdminTransport(StrEnum):
    """The two transports BR-ADMIN-ACCOUNTS.feature declares for admin scenarios.

    Deliberately NOT members of ``tests.harness.transport.Transport``:
    ``TRANSPORT_PROTOCOL`` maps every ``Transport`` member to an AdCP
    ``ResolvedIdentity.protocol`` consumed by ``_base.call_via``, and the admin
    UI is an HTML form surface with no AdCP protocol — a member there would have
    to be given a fabricated one, which is a lie in the AdCP enum rather than a
    naming inconvenience. Because ``StrEnum`` members ARE ``str``, a value that
    leaks into ``dispatch_request`` misses ``transport_map`` and raises
    "unrecognized wire transport" loudly instead of dispatching somewhere wrong.

    The ``e2e_`` prefix on ``E2E`` is load-bearing: the ``ctx`` fixture stashes
    ``e2e_config`` (and hard-errors on an unreachable stack) for any param whose
    value starts with it, and ``_outcome_helpers.is_e2e()`` keys on the same
    prefix.
    """

    INTEGRATION = "admin_integration"  # Flask test_client, in-process
    E2E = "e2e_admin"  # requests.Session against the live stack


@dataclass(frozen=True)
class GamTokenEndpoint:
    """The token endpoint a seeded GAM service account names as its ``token_uri``.

    It records every token request and refuses it, so a GAM call made with the account
    fails right after asking for its token, without reaching Google's token service.
    """

    url: str
    _request_bodies: Callable[[], list[bytes]]

    def request_bodies(self) -> list[bytes]:
        """The body of each token request the endpoint received, oldest first."""
        return self._request_bodies()


#: Why the deployment's GAM OAuth client has no live-server realization. A configured GAM
#: network does not supply one: its settings carry a service-account key.
_NO_GAM_OAUTH_CLIENT_ON_E2E = e2e_unsupported(
    "the live server has no GAM OAuth client and no refresh token for it: no setting carries "
    "either, and googleads exchanges a refresh token at Google's fixed token endpoint, so no "
    "stand-in can answer that exchange"
)

#: Why a completed orders sync is graded in process only. The configured network's orders sync reads
#: every order and line item on the network in one request, which doesn't finish within the admin
#: client's read timeout; the answer's shape is graded in process, on the stand-in network.
_ORDERS_SYNC_COMPLETES_IN_PROCESS_ONLY = e2e_unsupported(
    "the configured network's orders sync reads every order and line item in one request, which "
    "doesn't finish within the admin client's read timeout; the answer's shape is graded in process "
    "on the stand-in network"
)

#: What Google answers the network lookup of a service-account key for a network that key
#: cannot reach, as the stand-in network's keywords (``stub_gam_client``).
_CONFIGURED_GAM_REFUSAL = {"network_fault": "AuthenticationError.NETWORK_NOT_FOUND"}

#: The one advertiser (GAM company) the stand-in network of
#: ``AdminAccountEnv.onboard_gam_on_a_network_it_reaches`` holds.
STAND_IN_ADVERTISER_ID = "3000777"


class PendingApproval(NamedTuple):
    """The ids of a media buy awaiting the seller's approval, and of its approval step."""

    tenant_id: str
    media_buy_id: str
    context_id: str
    step_id: str


def _product_edit_path(tenant_id: str, product_id: str) -> str:
    return f"/tenant/{tenant_id}/products/{product_id}/edit"


def _failing_mock(**faults: bool) -> Any:
    """The mock's settings with *faults* injected (``TestBehavior``): what a record that fails an operation holds."""
    from src.adapters import mock
    from src.adapters.mock.settings import TestBehavior

    return mock.Settings(test_behavior=TestBehavior(**faults))


class AdminAccountEnv(AdServerRecordMixin):
    """Test environment for admin account management BDD scenarios.

    Manages Flask test client lifecycle, authentication, and test data setup.
    Used as a context manager inside the _harness_env BDD fixture.

    Supports two modes:
    - ``integration``: Flask test_client (default, in-process)
    - ``e2e``: requests.Session against the live stack
    """

    DEFAULT_TENANT_ID = "bdd_admin_tenant"

    def __init__(self, *, mode: str = "integration", tenant_id: str | None = None, base_url: str | None = None) -> None:
        """
        Args:
            mode: ``integration`` (Flask test_client) or ``e2e`` (live stack).
                Defaults to the in-process transport; there is no auto-detection.
                An env that guesses its own transport from a
                process-global cannot tell "my caller wants e2e" from "the
                container exports a port for unrelated reasons", and a global
                cannot carry a different address per xdist worker at all.
            tenant_id: Tenant to operate on. Defaults to ``DEFAULT_TENANT_ID``.
                Pass an explicit id to drive the admin surface for a tenant some
                OTHER env already seeded — e.g. pairing with ``AccountSyncEnv`` to
                check that an admin edit does not orphan an account from the
                buyer's sync (salesagent-8sfr). ``_ensure_tenant_for_id`` already
                handled arbitrary ids; this just exposes it at construction.
            base_url: Where the live server is, e.g.
                ``http://myproj-server-gw2:8080``. REQUIRED for ``mode="e2e"``
                and meaningless otherwise. Supplied by whoever knows it — under
                BDD that is ``e2e_stack``, which synthesises a per-worker address.
        """
        if mode not in ("integration", "e2e"):
            raise ValueError(f"mode must be 'integration' or 'e2e', got {mode!r}")
        if mode == "e2e" and not base_url:
            raise ValueError(
                "mode='e2e' requires base_url — the caller knows the address, this env does not discover it"
            )

        self._mode = mode
        self._base_url: str = base_url or ""
        self._client: AdminClient | None = None

        self._tenant_id: str = tenant_id or self.DEFAULT_TENANT_ID
        self._created_account_ids: list[str] = []
        #: (trigger name, table) of every fault :meth:`fail_writes_of` installed.
        self._database_faults: list[tuple[str, str]] = []
        #: The in-process scripted model origin (:meth:`script_ai_connection_test`), once started.
        self._llm_origin: str | None = None
        #: The GAM service-account token endpoint (:meth:`gam_token_endpoint`), once started.
        self._token_endpoint: GamTokenEndpoint | None = None
        #: What ``__exit__`` closes besides the client: the in-process origins, the LLM
        #: variable, every deployment setting a Given patched onto this process's settings, the
        #: stand-in GAM network, and this tenant's ad server, put back.
        self._in_process_cleanups = ExitStack()

    @property
    def mode(self) -> str:
        """Current transport mode: 'integration' or 'e2e'."""
        return self._mode

    @property
    def is_e2e(self) -> bool:
        """Whether the routes run on the live server, which :func:`realize_e2e` setup branches on."""
        return self._mode == "e2e"

    def __enter__(self) -> AdminAccountEnv:
        # Not a BaseTestEnv, so it keeps its own __enter__ — but it owes the same
        # guarantee. Python does not call __exit__ when __enter__ raises, so a
        # failure in _setup would strand the admin client for the rest of
        # the process. __exit__ is None-safe, so calling it here is what releases it.
        try:
            # Compose the app before a Given patches the settings, as BaseTestEnv does.
            # ``src.app`` calls ``load_settings()`` the first time a process imports it,
            # which replaces the settings object. ``serve_gam_network`` reaches that import
            # (``stand_in_quota_wait``), so a setting patched before it sits on an object
            # nothing reads. Not on e2e: the server there is another process.
            if not self.is_e2e:
                import src.app  # noqa: F401
            self._client = AdminClient(self._base_url if self._mode == "e2e" else None)
            self._setup()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            self._cleanup()
        finally:
            if self._client is not None:
                self._client.close()
                self._client = None

    def _setup(self) -> None:
        """Put in place what the env needs before its first step, once the client is open.

        A subclass extends this, and releases whatever it acquires here in ``_cleanup``,
        which also runs when this raises part-way.
        """
        self._ensure_tenant()

    def _cleanup(self) -> None:
        """Release what ``_setup`` and the scenario's steps left behind."""
        self._in_process_cleanups.close()
        self._llm_origin = None
        self._token_endpoint = None
        self._drop_database_faults()
        self._cleanup_accounts()

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    @property
    def client(self) -> AdminClient:
        """The admin client this env drives, open between ``__enter__`` and ``__exit__``."""
        assert self._client is not None, "AdminAccountEnv is not entered"
        return self._client

    # ── Auth ──────────────────────────────────────────────────────────────

    def authenticate(self, tenant_id: str | None = None) -> None:
        """State a super-admin session for *tenant_id* (this env's tenant by default)."""
        self.client.authenticate(tenant_id or self._tenant_id)

    def authenticate_as_tenant_user(
        self, email: str, *, tenant_id: str | None = None, auth_method: str | None = None
    ) -> None:
        """Make *email* an active admin user of *tenant_id*, unless it is one, and state its session.

        *tenant_id* is this env's tenant by default. *auth_method* ``oidc`` states a sign-in
        through that tenant's SSO. Not a super admin, so ``require_tenant_access`` reaches the
        route through the tenant's ``users`` row, the path every tenant's own operators take.
        """
        from sqlalchemy import select

        from src.core.database.models import User
        from tests.factories import UserFactory

        tenant_id = tenant_id or self._tenant_id
        with self._seeding(tenant_id) as (session, tenant):
            if session.scalars(select(User).filter_by(tenant_id=tenant_id, email=email)).first() is None:
                UserFactory(tenant=tenant, email=email, role="admin")
        self.client.state_session(member_session_payload(email, tenant_id, auth_method=auth_method))

    def authenticate_as_super_admin_checked_at(self, email: str, checked_at: float | None) -> None:
        """State the session a sign-in as *email* left, whose super-admin answer was cached at *checked_at*.

        *email* need be on no configured list: until the cache is older than
        ``SUPER_ADMIN_RECHECK_SECONDS`` the session alone says it is a super admin.
        """
        self.client.state_session(admin_session_payload(self._tenant_id, email=email, checked_at=checked_at))

    def clear_auth(self) -> None:
        """Clear the authenticated session."""
        self.client.clear_auth()

    # ── The deployment ────────────────────────────────────────────────────
    #
    # A fact the live stack's server already has (docker-compose.e2e.yml sets it on
    # adcp-server, and the feature names the same value, so the two change together) is
    # patched onto this process's settings only, which the app reads on each request.

    def _patch_in_process_setting(self, field: str, value: object) -> None:
        if self._mode == "e2e":
            return
        from unittest.mock import patch

        from src.core.config import get_settings

        self._in_process_cleanups.enter_context(patch.object(get_settings().runtime, field, value))

    def name_super_admin_domain(self, domain: str) -> None:
        """Make *domain* the deployment's ``SUPER_ADMIN_DOMAIN``."""
        self._patch_in_process_setting("super_admin_domain", domain)

    def serve_many_tenants(self) -> None:
        """Make this a multi-tenant deployment (``ADCP_MULTI_TENANT``), which lists its tenants to a super admin."""
        self._patch_in_process_setting("adcp_multi_tenant", True)

    # ── Routes ────────────────────────────────────────────────────────────

    def _url(self, path: str = "") -> str:
        return f"/tenant/{self._tenant_id}/accounts/{path}"

    @property
    def create_page_path(self) -> str:
        """The create-account form's path, which is also where the form posts."""
        return self._url("create")

    def get_list_page(self, status_filter: str | None = None) -> AdminResponse:
        """GET the accounts list page."""
        url = self._url()
        if status_filter:
            url += f"?status={status_filter}"
        return self.client.request("get", url)

    def get_create_page(self) -> AdminResponse:
        """GET the create account form."""
        return self.client.request("get", self.create_page_path)

    def post_create(self, form_data: dict[str, str]) -> AdminResponse:
        """POST the create account form, recording any row it created for cleanup."""
        return self._recording_new_accounts(lambda: self.client.request("post", self.create_page_path, data=form_data))

    def _recording_new_accounts(self, send: Callable[[], AdminResponse]) -> AdminResponse:
        """*send* a request, and record every account it created in this tenant for cleanup."""
        before = self._account_ids_in_tenant()
        response = send()
        self._created_account_ids.extend(self._account_ids_in_tenant() - before)
        return response

    def get_detail_page(self, account_id: str) -> AdminResponse:
        """GET the account detail page."""
        return self.client.request("get", self._url(account_id))

    def get_edit_page(self, account_id: str) -> AdminResponse:
        """GET the account edit form."""
        return self.client.request("get", self._url(f"{account_id}/edit"))

    def post_edit(self, account_id: str, form_data: dict[str, str]) -> AdminResponse:
        """POST the account edit form."""
        return self.client.request("post", self._url(f"{account_id}/edit"), data=form_data)

    def post_status_change(self, account_id: str, new_status: str) -> AdminResponse:
        """POST a status change via JSON API."""
        return self.client.request("post", self._url(f"{account_id}/status"), json={"status": new_status})

    # ── Super-admin forms and APIs that answer with an operator refusal ──

    #: The create-tenant form's page, which is also where the form posts.
    CREATE_TENANT_PAGE = "/create_tenant"

    def submit_create_tenant(
        self,
        form_data: dict[str, str],
        *,
        from_page: str | None,
        browser_headers: dict[str, str | None] | None = None,
    ) -> AdminResponse:
        """POST the create-tenant form as a browser does from *from_page*, or from nowhere.

        *from_page* and *browser_headers* are as :meth:`AdminClient.submit` takes them.
        """
        return self.client.submit(
            self.CREATE_TENANT_PAGE, form_data, from_page=from_page, browser_headers=browser_headers
        )

    def submit_create_account(self, form_data: dict[str, str], *, from_create_page: bool) -> AdminResponse:
        """POST the create-account form as a browser does, recording any row it created for cleanup."""
        path = self.create_page_path
        return self._recording_new_accounts(
            lambda: self.client.submit(path, form_data, from_page=path if from_create_page else None)
        )

    def get_recent_activities(self) -> AdminResponse:
        """GET this tenant's recent activity as the activity feed's fallback poll reads it."""
        return self.client.request(
            "get", f"/tenant/{self._tenant_id}/activities", headers={"Accept": "application/json"}
        )

    def submit_create_product(self, form_data: dict[str, Any]) -> AdminResponse:
        """POST the add-product form as a browser does from its page."""
        path = self.products_path("add")
        return self.client.submit(path, form_data, from_page=path)

    def submit_creative_agent_add(self, form_data: dict[str, str]) -> AdminResponse:
        """POST the add-creative-agent form as a browser does from its page."""
        path = f"/tenant/{self._tenant_id}/creative-agents/add"
        return self.client.submit(path, form_data, from_page=path)

    def submit_product_edit(self, tenant_id: str, product_id: str, form_data: dict[str, Any]) -> AdminResponse:
        """POST *tenant_id*'s product *product_id* edit form as a browser does from its page."""
        path = _product_edit_path(tenant_id, product_id)
        return self.client.submit(path, form_data, from_page=path)

    def post_product_edit_as_script(self, tenant_id: str, product_id: str, form_data: dict[str, Any]) -> AdminResponse:
        """POST *tenant_id*'s product *product_id* edit form as a script does: a form body, ``Accept: application/json``."""
        return self.client.request(
            "post", _product_edit_path(tenant_id, product_id), data=form_data, headers={"Accept": "application/json"}
        )

    def submit_inventory_profile_add(self, form_data: dict[str, Any]) -> AdminResponse:
        """POST the add-profile form as a browser does from the inventory page, and follow the answer."""
        return self.client.submit(
            self.inventory_profiles_path("add"), form_data, from_page=f"/tenant/{self._tenant_id}/inventory"
        )

    def submit_inventory_profile_edit(self, profile_id: str, form_data: dict[str, Any]) -> AdminResponse:
        """POST *profile_id*'s edit form as a browser does from its page, and follow the answer."""
        path = self.inventory_profiles_path(f"{self.inventory_profile_row_id(profile_id)}/edit")
        return self.client.submit(path, form_data, from_page=path)

    def delete_inventory_profile_row(self, row_id: int) -> AdminResponse:
        """DELETE the profile stored under *row_id*, as the list page's delete button does with fetch()."""
        return self.client.request(
            "delete",
            self.inventory_profiles_path(f"{row_id}/delete"),
            headers={"Content-Type": "application/json"},
        )

    def submit_inventory_profile_delete(self, profile_id: str) -> AdminResponse:
        """POST *profile_id*'s delete as a browser form does from the profiles list, and follow the answer."""
        path = self.inventory_profiles_path(f"{self.inventory_profile_row_id(profile_id)}/delete")
        return self.client.submit(path, {}, from_page=self.inventory_profiles_path())

    def start_inventory_sync(self) -> AdminResponse:
        """POST an inventory sync, as the settings page's sync button does with fetch()."""
        return self.start_inventory_sync_of(self._tenant_id, {"mode": "incremental"})

    def start_inventory_sync_of(self, tenant_id: str, body: dict[str, Any]) -> AdminResponse:
        """POST *body* to the inventory page's sync of *tenant_id*, as its scripts do with fetch()."""
        return self.client.request("post", f"/api/tenant/{tenant_id}/inventory/sync", json=body)

    def start_inventory_sync_as_script(self, tenant_id: str, accept: str | None) -> AdminResponse:
        """POST an inventory sync of *tenant_id* as a script does: no body, and *accept* (``None``: no ``Accept``)."""
        return self.client.request("post", f"/api/tenant/{tenant_id}/inventory/sync", headers={"Accept": accept})

    def save_adapter_config_as_script(self, accept: str | None) -> AdminResponse:
        """POST this tenant's adapter config as a script does: no body, and *accept* (``None``: no ``Accept``)."""
        return self.client.request("post", f"/api/tenant/{self._tenant_id}/adapter-config", headers={"Accept": accept})

    def create_gam_service_account(self, tenant_id: str | None = None) -> AdminResponse:
        """POST a GAM service account for *tenant_id* (this env's by default), as the settings page does with fetch()."""
        return self.client.request(
            "post",
            f"/tenant/{tenant_id or self._tenant_id}/gam/create-service-account",
            headers={"Content-Type": "application/json"},
        )

    def detect_gam_network(self, tenant_id: str, refresh_token: str, network_code: str | None = None) -> AdminResponse:
        """POST *refresh_token* to *tenant_id*'s GAM network detection, as the settings page does with fetch().

        Given *network_code*, the request names the network the operator picked from several.
        """
        body = {"refresh_token": refresh_token} | ({"network_code": network_code} if network_code else {})
        return self.client.request("post", f"/tenant/{tenant_id}/gam/detect-network", json=body)

    def post_adapter_update(self, tenant_id: str, body: dict[str, Any]) -> AdminResponse:
        """POST *body* to *tenant_id*'s adapter choice, as the settings page does with fetch()."""
        return self.client.request("post", f"/tenant/{tenant_id}/settings/adapter", json=body)

    def post_adapter_update_as_another_operator(self, body: dict[str, Any]) -> None:
        """POST *body* to this tenant's adapter choice from a browser of its own, while this env's request is open."""
        other = AdminClient(self._base_url if self._mode == "e2e" else None)
        try:
            other.authenticate(self._tenant_id)
            saved = other.request("post", f"/tenant/{self._tenant_id}/settings/adapter", json=body)
            assert saved.status_code == 200, f"the other operator's save answered {saved.status_code}"
        finally:
            other.close()

    def submit_adapter_update(self, form_data: dict[str, str]) -> AdminResponse:
        """POST this tenant's adapter choice as the settings page's form does without its script."""
        return self.client.submit(
            f"/tenant/{self._tenant_id}/settings/adapter", form_data, from_page=f"/tenant/{self._tenant_id}/settings"
        )

    def post_adapter_config(self, body: dict[str, Any]) -> AdminResponse:
        """POST this tenant's adapter connection config, as the adapter settings page does with fetch()."""
        return self.client.request("post", f"/api/tenant/{self._tenant_id}/adapter-config", json=body)

    def post_oidc_config(self, body: dict[str, str]) -> AdminResponse:
        """POST this tenant's OIDC configuration, as the users page does with fetch()."""
        return self.client.request("post", f"/auth/oidc/tenant/{self._tenant_id}/config", json=body)

    def post_management_api_tenant(self, body: dict[str, Any]) -> AdminResponse:
        """POST *body* to the tenant management API's create route, with a key it accepts."""
        return self.client.request(
            "post",
            "/api/v1/tenant-management/tenants",
            json=body,
            headers={"X-Tenant-Management-API-Key": self._stored_api_key("tenant_management_api_key")},
        )

    def put_management_api_tenant(self, tenant_id: str, body: dict[str, Any]) -> AdminResponse:
        """PUT *body* to the tenant management API's update route for *tenant_id*, with a key it accepts."""
        return self.client.request(
            "put",
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            json=body,
            headers={"X-Tenant-Management-API-Key": self._stored_api_key("tenant_management_api_key")},
        )

    def hard_delete_management_api_tenant(self, tenant_id: str) -> AdminResponse:
        """DELETE *tenant_id* through the tenant management API with ``hard_delete``, with a key it accepts."""
        return self.client.request(
            "delete",
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            json={"hard_delete": True},
            headers={"X-Tenant-Management-API-Key": self._stored_api_key("tenant_management_api_key")},
        )

    def seed_booked_buy(self, tenant_id: str) -> str:
        """An active media buy of *tenant_id*, whose package books a product the tenant holds; returns its id."""
        from tests.factories import MediaBuyFactory

        with self._seeding(tenant_id) as (_session, tenant):
            return MediaBuyFactory(tenant=tenant, status="active").media_buy_id

    def tenant_rows(self, tenant_id: str) -> dict[str, int]:
        """How many rows *tenant_id* holds in the tenant, product, media buy and package tables."""
        from sqlalchemy import func, select

        from src.core.database.models import MediaPackage

        with get_db_session() as session:
            return {
                model.__tablename__: session.scalar(
                    select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
                )
                or 0
                for model in (Tenant, Product, MediaBuy, MediaPackage)
            }

    # ── The routes that create a tenant ──
    #
    # Each asks for a tenant named *name* and reads JSON, so a refusal answers alike on all three.

    def create_tenant_by_management_api(self, name: str, posted: dict[str, Any]) -> AdminResponse:
        """Ask the tenant management API for a tenant *name*, with *posted* added to its required fields."""
        host = name.lower().replace("_", "-")
        return self.post_management_api_tenant(
            {
                "name": name,
                "subdomain": host,
                "virtual_host": f"{host}.example.com",
                "creator_email": f"operator@{host}.example.com",
                **posted,
            }
        )

    def create_tenant_by_form(self, name: str, posted: dict[str, Any]) -> AdminResponse:
        """Ask the super admin's create-tenant form for a tenant *name*, with *posted* added to its fields."""
        host = name.lower().replace("_", "-")
        return self.client.request(
            "post",
            self.CREATE_TENANT_PAGE,
            data={"name": name, "subdomain": name.lower(), "virtual_host": f"{host}.example.com", **posted},
            headers={"Accept": "application/json"},
        )

    def create_tenant_by_signup(self, name: str, posted: dict[str, Any]) -> AdminResponse:
        """Sign up the publisher *name* as a visitor who signed in for it, with *posted* added to the form.

        Signup needs a deployment that serves a wildcard domain, which the live stack is.
        """
        self.serve_many_tenants()
        self._patch_in_process_setting("sales_agent_domain", "sales-agent.example.com")
        host = name.lower().replace("_", "-")
        visitor = member_session_payload(f"publisher@{host}.example.com", auth_method=None)
        self.client.state_session({**visitor, "signup_flow": True})
        return self.client.request(
            "post",
            "/signup/provision",
            data={"publisher_name": name, **posted},
            headers={"Accept": "application/json"},
        )

    def principal_mappings_of(self, tenant_id: str) -> list[dict[str, Any]]:
        """The platform mapping of each principal of *tenant_id*, as stored."""
        from src.core.database.repositories.principal import PrincipalRepository

        with get_db_session() as session:
            return [
                dict(principal.platform_mappings) for principal in PrincipalRepository(session, tenant_id).list_all()
            ]

    def platform_mappings_of(self, principal_id: str) -> dict[str, Any]:
        """The platform mappings of this tenant's principal *principal_id*, as stored."""
        from src.core.database.repositories.principal import PrincipalRepository

        with get_db_session() as session:
            principal = PrincipalRepository(session, self._tenant_id).get(principal_id)
            assert principal is not None, f"this tenant has no principal {principal_id!r}"
            return dict(principal.platform_mappings)

    def ad_server_record_of(self, tenant_id: str) -> tuple[str, dict[str, Any]] | None:
        """*tenant_id*'s ``adapter_config`` record as stored, its ad-server id and its settings document; None when it chose none."""
        from src.core.database.repositories.adapter_config import read_adapter_config

        record = read_adapter_config(tenant_id)
        return None if record is None else (record.adapter_type, record.config_json)

    def order_name_template_of(self, tenant_id: str | None = None) -> str | None:
        """The order name template *tenant_id* (this env's tenant by default) has stored."""
        from sqlalchemy import select

        with get_db_session() as session:
            return session.scalars(
                select(Tenant.order_name_template).filter_by(tenant_id=tenant_id or self._tenant_id)
            ).one()

    def tenant_id_named(self, name: str) -> str | None:
        """The id of the stored tenant named *name*, or None."""
        from sqlalchemy import select

        with get_db_session() as session:
            return session.scalars(select(Tenant.tenant_id).filter_by(name=name)).one_or_none()

    @realize_e2e(e2e_unsupported("Google's IAM API has no stand-in the live server could be pointed at"))
    def serve_google_iam(self, *, before_answering: Callable[[], None]) -> None:
        """Google's IAM service creates each service account and key it is asked for, until ``__exit__``.

        *before_answering* runs while the request for the key is open, on a thread of its own, as
        another operator's request would: the admin app's session belongs to the thread.
        """
        from threading import Thread
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from google.api_core.exceptions import NotFound

        from src.core.config import get_settings
        from src.services.gcp_service_account_service import GCPServiceAccountService
        from tests.helpers.gam_credentials import service_account_json

        def _create_key(request: Any) -> SimpleNamespace:
            meanwhile = Thread(target=before_answering)
            meanwhile.start()
            meanwhile.join()
            return SimpleNamespace(private_key_data=service_account_json().encode())

        iam = MagicMock(name="google-iam")
        iam.get_service_account.side_effect = NotFound("no such service account")
        iam.create_service_account.side_effect = lambda request: SimpleNamespace(
            email=f"{request.account_id}@bdd-gcp-project.iam.gserviceaccount.com"
        )
        iam.create_service_account_key.side_effect = _create_key
        self._in_process_cleanups.enter_context(patch.object(GCPServiceAccountService, "iam_client", iam))
        self._in_process_cleanups.enter_context(patch.object(get_settings().auth, "gcp_project_id", "bdd-gcp-project"))

    def _stored_api_key(self, config_key: str) -> str:
        """Store the digest of a fixed key under *config_key*, the way production stores one, and return the key.

        Fixed rather than minted, so two scenarios storing it at once store the same digest.
        """
        from src.core.credentials import hash_token, token_prefix
        from src.core.database.repositories.tenant_management_config import TenantManagementConfigRepository

        key = f"sk-bdd-{config_key.replace('_', '-')}"
        with get_db_session() as session:
            TenantManagementConfigRepository(session).store_api_key(
                config_key, digest=hash_token(key), prefix=token_prefix(key), description="BDD admin scenarios"
            )
            session.commit()
        return key

    # ── Data setup ────────────────────────────────────────────────────────

    def create_account(
        self,
        name: str,
        status: str = "active",
        brand_domain: str | None = None,
        operator: str | None = None,
        billing: str | None = None,
        payment_terms: str | None = None,
    ) -> str:
        """Seed a test account through the production write path. Returns account_id.

        Goes through ``AccountUoW`` -> ``AccountRepository.create()`` rather than a
        raw ``session.add``, so a harness-seeded row obeys the same invariants a
        production-created one does — above all the natural-key collision refusal in
        ``_find_natural_key_conflict``. Seeding straight into the table would leave
        this helper as the one seam through which a test could establish a state
        production forbids (two accounts on one natural key), and a test that asserts
        on an impossible state proves nothing.

        Propagates ``NaturalKeyConflict`` deliberately: a scenario that seeds a
        duplicate key should fail loudly here rather than quietly produce a database
        the buyer's ``sync_accounts`` could never have created.
        """
        from src.core.database.repositories.uow import AccountUoW
        from tests.factories.account import AccountFactory
        from tests.factories.mint import mint_id

        account_id = mint_id("acc")

        with AccountUoW(self._tenant_id) as uow:
            assert uow.accounts is not None
            account = AccountFactory.build(
                tenant_id=self._tenant_id,
                account_id=account_id,
                name=name,
                status=status,
                brand={"domain": brand_domain} if brand_domain else None,
                operator=operator,
                billing=billing,
                payment_terms=payment_terms,
            )
            uow.accounts.create(account)

        self._created_account_ids.append(account_id)
        return account_id

    # ── Faults ────────────────────────────────────────────────────────────

    def fail_writes_of(self, table: str, *, column: str, value: str, message: str) -> None:
        """Make the database refuse to write the *table* row whose *column* is *value*, raising *message*.

        A ``BEFORE INSERT OR UPDATE`` trigger, so the fault is real on both transports: the
        route's own write fails in the database this env seeds, which the live server shares,
        and nothing in ``src/`` knows a test is running. Scoped to one row, because other
        scenarios write *table* in the same tenant at the same time. The trigger advances a
        sequence before it raises, and a rollback does not undo ``nextval``, so
        :meth:`database_faults_raised` shows the refusal was this one. ``__exit__`` drops it.
        """
        self.fail_writes_of_rows(table, where={column: value}, message=message)

    def fail_writes_of_rows(self, table: str, *, where: dict[str, str], message: str) -> None:
        """:meth:`fail_writes_of` for the *table* rows matching every ``column: value`` of *where*.

        For a fault one column cannot scope: a job's ``running`` write refused while its
        ``failed`` write, on the same row, is let through.
        """
        import uuid

        # Spliced into a plpgsql body: no quote, no format placeholder, no dollar quote.
        for literal in (*where, *where.values(), message):
            assert not set(literal) & set("'%$"), f"{literal!r} cannot be spliced into the trigger body"
        condition = " AND ".join(f"NEW.{column} = '{value}'" for column, value in where.items())
        name = f"bdd_fault_{uuid.uuid4().hex[:12]}"
        with get_db_session() as session:
            # exec_driver_sql, not text(): text() reads every ":word" in *message* as a bind parameter.
            connection = session.connection()
            connection.exec_driver_sql(f"CREATE SEQUENCE {name}_seq")
            connection.exec_driver_sql(
                f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $fault$\n"
                f"BEGIN\n"
                f"    IF {condition} THEN\n"
                f"        PERFORM nextval('{name}_seq');\n"
                f"        RAISE EXCEPTION '{message}';\n"
                f"    END IF;\n"
                f"    RETURN NEW;\n"
                f"END\n"
                f"$fault$"
            )
            connection.exec_driver_sql(
                f"CREATE TRIGGER {name} BEFORE INSERT OR UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION {name}()"
            )
            session.commit()
        self._database_faults.append((name, table))

    def database_faults_raised(self) -> int:
        """How many times the faults :meth:`fail_writes_of` installed have refused a write."""
        with get_db_session() as session:
            connection = session.connection()
            return sum(
                connection.exec_driver_sql(
                    f"SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM {name}_seq"
                ).scalar_one()
                for name, _ in self._database_faults
            )

    def _drop_database_faults(self) -> None:
        if not self._database_faults:
            return
        with get_db_session() as session:
            connection = session.connection()
            for name, table in self._database_faults:
                connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name} ON {table}")
                connection.exec_driver_sql(f"DROP FUNCTION IF EXISTS {name}()")
                connection.exec_driver_sql(f"DROP SEQUENCE IF EXISTS {name}_seq")
            session.commit()
        self._database_faults.clear()

    def inventory_profiles_path(self, path: str = "") -> str:
        """The inventory-profile routes of this tenant, which the page's modal posts to."""
        return f"/tenant/{self._tenant_id}/inventory-profiles/{path}"

    def _inventory_profile(self, profile_id: str) -> Any:
        from sqlalchemy import select

        from src.core.database.models import InventoryProfile

        with get_db_session() as session:
            stmt = select(InventoryProfile).filter_by(tenant_id=self._tenant_id, profile_id=profile_id)
            return session.scalars(stmt).first()

    def inventory_profile_format_options(self, profile_id: str) -> Any:
        """The stored declarations of *profile_id*, or None when there is no such profile."""
        profile = self._inventory_profile(profile_id)
        return None if profile is None else profile.format_options

    def inventory_profile_row_id(self, profile_id: str) -> int:
        """The integer id the edit route takes."""
        return self._inventory_profile(profile_id).id

    def authorize_publisher(self, domain: str) -> None:
        """Store *domain*'s adagents.json authorizing this tenant for one website, unless it is stored.

        The profile forms accept a publisher selector only for a publisher whose stored file
        authorizes the seller (``selector_selection``), as ``get_products`` sells it. Stored
        without a fetch, through the ingest service's apply half, as a seed stores it.
        """
        from scripts.setup.seed_products import seed_verified_website

        with get_db_session() as session:
            if seed_verified_website(session, self._tenant_id, domain):
                session.commit()

    def link_product_to_inventory_profile(self, product_id: str, profile_id: str) -> None:
        """Store a product *product_id* of this tenant that is built from the profile *profile_id*."""
        from tests.factories import ProductFactory

        row_id = self.inventory_profile_row_id(profile_id)
        with self._seeding() as (_, tenant):
            ProductFactory(tenant=tenant, product_id=product_id, inventory_profile_id=row_id)

    def seed_product(self, product_id: str, *, tenant_id: str, **columns: Any) -> None:
        """Store a product *product_id* of *tenant_id* with one fixed CPM pricing option, as its edit form shows it.

        *columns* are further ``ProductFactory`` fields.
        """
        from tests.factories import PricingOptionFactory, ProductFactory

        with self._seeding(tenant_id) as (_, tenant):
            product = ProductFactory(tenant=tenant, product_id=product_id, **columns)
            PricingOptionFactory(product=product, pricing_model="cpm", currency="USD", is_fixed=True)

    def seed_own_product(self) -> str:
        """:meth:`seed_product` for this env's tenant, under an id of its own; the id."""
        import uuid

        product_id = f"bdd_own_{uuid.uuid4().hex[:10]}"
        self.seed_product(product_id, tenant_id=self._tenant_id)
        return product_id

    def seed_principal(
        self, principal_id: str, *, platform_mappings: dict[str, Any], tenant_id: str | None = None
    ) -> None:
        """Store an advertiser *principal_id* of *tenant_id* (this env's by default), registered with *platform_mappings*."""
        from tests.factories import PrincipalFactory

        with self._seeding(tenant_id) as (_, tenant):
            PrincipalFactory(tenant=tenant, principal_id=principal_id, platform_mappings=platform_mappings)

    def seed_media_buy_package(
        self, media_buy_id: str, package_id: str, *, budget: Decimal, created_budget: float
    ) -> None:
        """Store a draft buy *media_buy_id* of this tenant holding *package_id*, its budget updated since creation.

        The package's ``budget`` column holds *budget*, the value ``update_media_buy`` writes, and its
        ``package_config`` keeps *created_budget*, the budget the package was created with.
        Draft, so the page asks no ad server for delivery.
        """
        from tests.factories import MediaBuyFactory, MediaPackageFactory, PrincipalFactory

        with self._seeding() as (_, tenant):
            buy = MediaBuyFactory(
                tenant=tenant, principal=PrincipalFactory(tenant=tenant), media_buy_id=media_buy_id, status="draft"
            )
            MediaPackageFactory(
                media_buy=buy,
                package_id=package_id,
                budget=budget,
                package_config={"package_id": package_id, "budget": created_budget},
            )

    def seed_active_buy_reporting(self, media_buy_id: str, *, impressions: int, spend: float) -> None:
        """Store an active buy *media_buy_id* of this tenant whose ad server reports *impressions* and *spend*.

        The buy books the product its packages name, on its principal's own account, and the
        mock ad server answers its delivery read with the seeded row (``delivery_simulation_configs``),
        in-process and on the live stack alike.
        """
        self._seed_buy_reporting(media_buy_id, status="active", impressions=impressions, spend=spend)

    def seed_approved_buy_starting_next_week(self, media_buy_id: str, *, impressions: int, spend: float) -> None:
        """Store an approved buy *media_buy_id* whose flight starts in seven days, its ad server reporting the figures.

        As :meth:`seed_active_buy_reporting`, with a flight that has not started, so the buy has
        no delivery to report whatever its ad server answers.
        """
        start = datetime.now(UTC).date() + timedelta(days=7)
        self._seed_buy_reporting(
            media_buy_id,
            status="approved",
            impressions=impressions,
            spend=spend,
            start_date=start,
            end_date=start + timedelta(days=30),
        )

    def _seed_buy_reporting(
        self, media_buy_id: str, *, status: str, impressions: int, spend: float, **flight: date
    ) -> None:
        """Store the buy *media_buy_id* in *status*, and the mock ad server's answer to its delivery read.

        *flight* is the buy's ``start_date``/``end_date`` where the scenario names one; the factory's otherwise.
        """
        from tests.factories import DeliverySimulationConfigFactory, MediaBuyFactory, PrincipalFactory

        with self._seeding() as (_, tenant):
            MediaBuyFactory(
                tenant=tenant,
                principal=PrincipalFactory(tenant=tenant),
                media_buy_id=media_buy_id,
                status=status,
                **flight,
            )
            DeliverySimulationConfigFactory(
                tenant=tenant,
                media_buy_id=media_buy_id,
                response_payload={
                    "media_buy_id": media_buy_id,
                    "reporting_period": {"start": "2026-01-01T00:00:00+00:00", "end": "2026-01-31T00:00:00+00:00"},
                    "totals": {"impressions": impressions, "spend": spend},
                    "by_package": [],
                    "currency": "USD",
                },
            )

    def _product_of_buy(self, media_buy_id: str) -> str:
        """The product the one package of the buy *media_buy_id* books."""
        with self._seeding() as (session, _):
            buy = session.get(MediaBuy, media_buy_id)
            assert buy is not None, f"no buy {media_buy_id!r}"
            (package,) = buy.packages
            return package.product_id

    def request_deletion_of_buy_product(self, media_buy_id: str) -> AdminResponse:
        """The seller asks the Admin UI's product delete route to delete the product the buy's package books."""
        return request_product_deletion(self.client, self._tenant_id, self._product_of_buy(media_buy_id))

    def archive_buy_product(self, media_buy_id: str) -> None:
        """The seller archives the product the buy's one package books, through the Admin UI's archive route."""
        product_id = self._product_of_buy(media_buy_id)
        response = request_product_archival(self.client, self._tenant_id, product_id)
        assert response.status_code == 200, (
            f"archiving {product_id!r} answered {response.status_code}: {response.data!r}"
        )

    def put_buy_on_account(self, media_buy_id: str, *, status: str) -> None:
        """The buy *media_buy_id* is on a new account of its principal's, in *status*."""
        from tests.helpers.account_seeding import put_buy_on_new_account

        with self._seeding() as (session, tenant):
            buy = session.get(MediaBuy, media_buy_id)
            assert buy is not None, f"no buy {media_buy_id!r}"
            put_buy_on_new_account(tenant, buy.principal, buy, status=status)

    def get_media_buy_page(self, media_buy_id: str) -> AdminResponse:
        """GET the operator's page for the buy *media_buy_id*."""
        return self.client.request("get", f"/tenant/{self._tenant_id}/media-buy/{media_buy_id}")

    def catalog_first_publisher_leaderboard(self, tenant_id: str) -> None:
        """Both publishers of ``TWO_PUBLISHER_PROPERTIES`` authorize *tenant_id*, and the first catalogs a leaderboard."""
        from tests.factories.product import catalog_first_publisher_leaderboard

        with self._seeding(tenant_id) as (_, tenant):
            catalog_first_publisher_leaderboard(tenant)

    def onboard_gam(
        self,
        *,
        tenant_id: str | None = None,
        service_account_email: str | None = None,
        connected: bool = True,
        service_account_json: str | None = None,
        **network: Any,
    ) -> None:
        """Leave *tenant_id* (this env's tenant by default) with the rows GAM onboarding writes.

        The tenant authenticates with an OAuth refresh token. A tenant not *connected* keeps its
        network code and stores no credential, as one whose connection was never authorized or
        was removed. With *service_account_json*, the tenant authenticates with that service
        account instead; with *service_account_email*, with a service account of that email,
        as one the settings page created. *network* overrides GAM's settings, such as
        ``network_code=None`` for a tenant that never entered one.
        """
        from src.adapters import gam
        from src.adapters.gam.settings import ServiceAccount
        from tests.helpers.gam_credentials import service_account_json as key_document
        from tests.utils.tenant_setup import onboard_gam

        with self._seeding(tenant_id) as (session, tenant):
            onboard_gam(tenant, trafficker_id="bdd_trafficker")
            if service_account_email is not None:
                service_account_json = key_document(client_email=service_account_email)
            with edited_settings(AdapterConfigRepository(session, tenant.tenant_id), gam) as settings:
                if service_account_json is not None:
                    settings.auth = ServiceAccount.for_key(service_account_json)
                elif not connected:
                    settings.auth = None
                for name, value in network.items():
                    setattr(settings, name, value)

    def seed_gam_line_item(self, line_item_id: str, **columns: Any) -> None:
        """Store the GAM line item *line_item_id* of this env's tenant, as an orders sync does; *columns* are ``GAMLineItem`` columns."""
        from tests.factories import GAMLineItemFactory

        with self._seeding() as (_, tenant):
            GAMLineItemFactory(tenant=tenant, line_item_id=line_item_id, **columns)

    def gam_token_endpoint(self) -> GamTokenEndpoint:
        """The token endpoint for a GAM service account this env seeds, started on first use.

        It refuses every token request with 400, as Google refuses an assertion it does not
        accept. In process: a loopback origin of this env's own. Over e2e: the compose
        ``webhook-capture`` service under a fresh key, at the plain-HTTP address the server
        reaches it by. The service records any body, and answers a form post, which is not
        JSON, with 400.
        """
        if self._token_endpoint is None:
            self._token_endpoint = (
                self._e2e_token_endpoint() if self._mode == "e2e" else self._in_process_token_endpoint()
            )
        return self._token_endpoint

    def _e2e_token_endpoint(self) -> GamTokenEndpoint:
        from tests.e2e._webhook_capture import CAPTURE_READBACK_ORIGIN, register_capture_key
        from tests.e2e.webhook_capture_service import webhook_path

        key, received = register_capture_key()
        return GamTokenEndpoint(
            f"{CAPTURE_READBACK_ORIGIN}{webhook_path(key)}", lambda: [request.content for request in received.raw()]
        )

    def _in_process_token_endpoint(self) -> GamTokenEndpoint:
        from tests.helpers.local_http_origin import run_local_origin

        origin = self._in_process_cleanups.enter_context(run_local_origin())
        origin.respond_with(400, body=b'{"error": "invalid_grant"}')
        return GamTokenEndpoint(f"{origin.base_url}/token", lambda: [request.body for request in origin.requests])

    def _onboard_gam_with_configured_key(self, *, tenant_id: str) -> None:
        """The configured network's key, on a tenant that keeps the network code GAM onboarding writes."""
        from tests.harness.gam_network import configured_network

        self.onboard_gam(tenant_id=tenant_id, service_account_json=configured_network().service_account_json)

    @realize_e2e(_onboard_gam_with_configured_key)
    def onboard_gam_with_service_account_key(self, *, tenant_id: str) -> None:
        """:meth:`onboard_gam` for *tenant_id*, authenticating to GAM with a service account key.

        In-process the key is a throwaway one: the stand-in network (:meth:`serve_gam_network`)
        reads no key. On e2e it is the configured network's key
        (``ToolingSettings.gam_suite_network``), so the live server calls Google with a key
        Google accepts, for the tenant's network code, which that key cannot reach.
        """
        from tests.helpers.gam_credentials import service_account_json

        self.onboard_gam(tenant_id=tenant_id, service_account_json=service_account_json())

    def _onboard_gam_on_the_configured_network(self, *, tenant_id: str) -> None:
        """*tenant_id* onboarded to the configured network, by its key and its own network code."""
        from tests.harness.gam_network import configured_network
        from tests.utils.tenant_setup import onboard_gam

        with self._seeding(tenant_id) as (_, tenant):
            onboard_gam(tenant, trafficker_id=None, network=configured_network())

    @realize_e2e(_onboard_gam_on_the_configured_network)
    def onboard_gam_on_a_network_it_reaches(self, *, tenant_id: str) -> None:
        """*tenant_id* onboarded to Google Ad Manager on a network its credentials reach.

        In-process the tenant holds a throwaway service account key, and GAM is the stand-in
        network (:meth:`serve_gam_network`), which answers for any network code and holds one
        advertiser, :data:`STAND_IN_ADVERTISER_ID`. On e2e it is the configured network
        (``ToolingSettings.gam_suite_network``): its key and its network code, so the live server
        calls Google for a network Google lets the key reach.
        """
        from tests.helpers.gam_credentials import service_account_json

        self.onboard_gam(tenant_id=tenant_id, service_account_json=service_account_json())
        self._serve_the_stand_in_network()

    def _serve_the_stand_in_network(self) -> None:
        """GAM is the stand-in network, holding the one advertiser :data:`STAND_IN_ADVERTISER_ID`."""
        from tests.helpers.gam_client import SoapObject

        self.serve_gam_network(
            companies=(SoapObject(id=int(STAND_IN_ADVERTISER_ID), name="Stand-in advertiser", type="ADVERTISER"),)
        )

    def _save_gam_service_account_for_the_configured_network(self, *, tenant_id: str) -> AdminResponse:
        from tests.harness.gam_network import configured_network

        network = configured_network()
        return self._save_gam_service_account(tenant_id, network.service_account_json, network.network_code)

    @realize_e2e(_save_gam_service_account_for_the_configured_network)
    def save_gam_service_account_for_a_network_it_reaches(self, *, tenant_id: str) -> AdminResponse:
        """POST a service account key and a network it reaches to *tenant_id*'s GAM configuration, as the page does.

        In-process the key is a throwaway one and GAM is the stand-in network, which answers any
        key and network code (:meth:`onboard_gam_on_a_network_it_reaches`). On e2e they are the
        configured network's key and code (``ToolingSettings.gam_suite_network``), which Google
        answers.
        """
        from tests.helpers.gam_credentials import service_account_json

        self._serve_the_stand_in_network()
        return self._save_gam_service_account(tenant_id, service_account_json(), "12345678")

    def _save_gam_service_account(self, tenant_id: str, key: str, network_code: str) -> AdminResponse:
        body = {"auth_method": "service_account", "service_account_json": key, "network_code": network_code}
        return self.fetch_tenant_route(tenant_id, "gam/configure", body)

    def _configured_network_advertiser_id(self) -> str:
        from tests.harness.gam_network import configured_network

        return configured_network().advertiser_id

    @realize_e2e(_configured_network_advertiser_id)
    def advertiser_on_the_reached_network(self) -> str:
        """An advertiser the network of :meth:`onboard_gam_on_a_network_it_reaches` holds: its company id."""
        return STAND_IN_ADVERTISER_ID

    def store_unreadable_settings(self, tenant_id: str | None = None) -> None:
        """*tenant_id* (this env's tenant by default) runs GAM, with a stored settings document GAM's ``Settings`` refuse.

        It holds a setting GAM doesn't declare, the state a record left by a newer or older build
        would be in. Written past the settings store, which only stores settings that validate.
        Another tenant is one this env seeded for the scenario, so nothing restores its record.
        """
        from src.adapters import gam
        from tests.factories import AdapterConfigFactory

        unreadable = {"no_such_setting": True}
        if tenant_id is None:
            self._store_ad_server_record(gam.ID, unreadable)
            return
        with self._seeding(tenant_id) as (_session, tenant):
            AdapterConfigFactory(tenant=tenant, adapter_type=gam.ID, settings=unreadable)

    @contextmanager
    def _record_seeding(self) -> Iterator[tuple[Session, Tenant]]:
        """The record mixin's tenant: this env's, read in a factory session that commits."""
        with self._seeding() as seeded:
            yield seeded

    def _on_ad_server_exit(self, cleanup: Callable[[], None]) -> None:
        """The record mixin's restore runs as the env exits, in either mode."""
        self._in_process_cleanups.callback(cleanup)

    def seller_adapter(self, tenant_id: str | None = None) -> Any:
        """*tenant_id*'s ad server (this env's tenant by default), built as production builds it, from its record.

        Production's factory reads the record and its settings (``seller_connections``) and builds
        the adapter for the seller (``AdServerConnection.seller_adapter``) with its real builders: a
        GAM adapter signs in to the network its settings name. The tenant has one connection.
        """
        from src.core.adapter_factory import seller_connections

        (connection,) = seller_connections(tenant_id or self._tenant_id)
        return connection.seller_adapter()

    def build_seller_ad_server(self, tenant_id: str | None = None) -> tuple[type, Any]:
        """Build *tenant_id*'s ad server (this env's tenant by default) as production does; answer the class built and its settings.

        Production's factory reads the record and its settings (``seller_connections``) and builds
        the adapter for the seller (``AdServerConnection.seller_adapter``). The ad server itself is stood in for at
        the factory's one constructor call, so no build reaches Google; the class and the settings
        are the ones that call was handed, which the stand-in records (``built_adapters``).
        """
        from tests.harness._mixins import ad_server_stand_in

        with ad_server_stand_in() as builder:
            self.seller_adapter(tenant_id)
        ((adapter_class, settings),) = builder.built_adapters
        return adapter_class, settings

    def seed_running_inventory_sync(self, sync_id: str, *, tenant_id: str | None = None, **columns: Any) -> None:
        """Store an inventory sync *sync_id* of *tenant_id* (this env's by default), still running.

        It started a moment ago and reports progress, unless *columns* (further ``SyncJob``
        columns) say otherwise.
        """
        from tests.factories import SyncJobFactory

        with self._seeding(tenant_id) as (_, tenant):
            SyncJobFactory(tenant=tenant, sync_id=sync_id, **columns)

    def seed_running_job(
        self,
        sync_id: str,
        sync_type: str = "inventory",
        *,
        tenant_id: str | None = None,
        started: timedelta,
        last_write: timedelta | None = None,
    ) -> None:
        """Store a running job *sync_id* of *sync_type* that started *started* ago.

        With *last_write*, its last progress write was that long ago. With none, it has
        written no progress; :meth:`report_sync_progress` then has it write one now.
        """
        from src.core.database.repositories.sync_job import stamp_progress
        from tests.factories import SyncJobFactory

        now = datetime.now(UTC)
        progress = (
            None if last_write is None else stamp_progress({"phase": "Discovering Ad Units"}, at=now - last_write)
        )
        with self._seeding(tenant_id) as (_, tenant):
            SyncJobFactory(
                tenant=tenant, sync_id=sync_id, sync_type=sync_type, started_at=now - started, progress=progress
            )

    def report_sync_progress(self, sync_id: str) -> None:
        """Have the job *sync_id* write its progress now, through the write the sync's thread makes for each phase."""
        from src.services.background_sync_service import _update_sync_progress

        _update_sync_progress(sync_id, {"phase": "Discovering Ad Units", "phase_num": 1, "total_phases": 6, "count": 0})

    def sync_job_by_api(self, sync_id: str) -> dict[str, Any]:
        """The sync API's record of the job *sync_id*; fails when the API does not know the job."""
        status = self.sync_status_by_api(sync_id)
        assert status.status_code == 200, f"The sync API does not know job {sync_id!r}: {status.status_code}"
        return status.get_json()

    def wait_for_sync_to_finish(self, sync_id: str, *, timeout: float = 30.0) -> dict[str, Any]:
        """The sync API's status of the job *sync_id* once it has stopped running, for a sync a thread runs."""
        import time

        deadline = time.monotonic() + timeout
        while True:
            job = self.sync_job_by_api(sync_id)
            if job["status"] not in ("pending", "running") or time.monotonic() > deadline:
                return job
            time.sleep(0.2)

    def products_path(self, path: str = "") -> str:
        """The product routes of this tenant, which the product forms post to."""
        return f"/tenant/{self._tenant_id}/products/{path}"

    def agent_host(self) -> str:
        """The hostname this tenant's agent answers at (``Tenant.virtual_host_name``)."""
        from src.core.database.models import Tenant

        with get_db_session() as session:
            tenant = session.get(Tenant, self._tenant_id)
            assert tenant is not None, f"no tenant {self._tenant_id!r}"
            return tenant.virtual_host_name

    def stored_implementation_config(self, product_id: str) -> dict[str, Any] | None:
        """The ad-server configuration this tenant's product *product_id* is stored with.

        Raises:
            AssertionError: The tenant holds no such product.
        """
        from sqlalchemy import select

        from src.core.database.models import Product

        with get_db_session() as session:
            stmt = select(Product).filter_by(tenant_id=self._tenant_id, product_id=product_id)
            product = session.scalars(stmt).first()
            assert product is not None, f"no product {product_id!r} is stored"
            return product.implementation_config

    def product_is_stored(self, product_id: str) -> bool:
        """Whether this tenant holds a product *product_id*."""
        from sqlalchemy import select

        from src.core.database.models import Product

        with get_db_session() as session:
            stmt = select(Product.product_id).filter_by(tenant_id=self._tenant_id, product_id=product_id)
            return session.scalars(stmt).first() is not None

    def get_account_from_db(self, *, name: str | None = None, account_id: str | None = None) -> Account | None:
        """Look up an account in the database."""
        from sqlalchemy import select

        with get_db_session() as session:
            stmt = select(Account).where(Account.tenant_id == self._tenant_id)
            if name:
                stmt = stmt.where(Account.name == name)
            if account_id:
                stmt = stmt.where(Account.account_id == account_id)
            return session.scalars(stmt).first()

    def accounts_on_natural_key(self, *, domain: str, operator: str) -> list[Account]:
        """Accounts a natural key resolves to, through the production query.

        Uses ``AccountRepository.list_by_natural_key`` — the same call
        ``_resolve_by_natural_key`` makes for ambiguity detection — so a scenario
        asserting on the key grades what a buyer's ``sync_accounts`` entry would
        actually see. ``limit`` is above production's 2 so a failure message can
        report how many rows really collide.
        """
        from src.core.database.repositories.account import AccountRepository

        with get_db_session() as session:
            repo = AccountRepository(session, self._tenant_id)
            accounts = repo.list_by_natural_key(operator=operator, brand_domain=domain, limit=5)
            for account in accounts:
                session.expunge(account)
            return accounts

    def accounts_with_brand_domain(self, domain: str) -> list[Account]:
        """Accounts in this tenant whose brand carries ``domain``.

        Owned by the env rather than read with a raw session in the step, so the
        lookup follows whichever DB the transport selected.
        """
        from sqlalchemy import select

        with get_db_session() as session:
            accounts = session.scalars(select(Account).where(Account.tenant_id == self._tenant_id)).all()
            matches = [a for a in accounts if a.brand and a.brand.domain == domain]
            for account in matches:
                session.expunge(account)
            return matches

    def get_account_id_by_name(self, name: str) -> str | None:
        """Get account_id by name."""
        account = self.get_account_from_db(name=name)
        return account.account_id if account else None

    # ── Internal ──────────────────────────────────────────────────────────

    @contextmanager
    def _factory_session(self) -> Iterator[Session]:
        """A session the factories write through, committed when the block exits."""
        with get_db_session() as session, bind_factories_to_session(session):
            yield session
            session.commit()

    @contextmanager
    def _seeding(self, tenant_id: str | None = None) -> Iterator[tuple[Session, Tenant]]:
        """:meth:`_factory_session`, with the tenant *tenant_id* (this env's by default) read in it."""
        with self._factory_session() as session:
            tenant = session.get(Tenant, tenant_id or self._tenant_id)
            assert tenant is not None, f"no tenant {tenant_id or self._tenant_id!r}"
            yield session, tenant

    def _ensure_tenant(self) -> None:
        """Ensure the default test tenant exists."""
        self._ensure_tenant_for_id(self._tenant_id)

    def _ensure_tenant_for_id(self, tenant_id: str) -> None:
        """Ensure a tenant with the given ID exists in the database."""
        with get_db_session() as session:
            from sqlalchemy import select

            existing = session.scalars(select(Tenant).where(Tenant.tenant_id == tenant_id)).first()
            if not existing:
                tenant = create_tenant_with_timestamps(
                    tenant_id=tenant_id,
                    name=f"BDD Test Tenant {tenant_id}",
                    subdomain=f"bdd-{tenant_id}".replace("_", "-"),
                    is_active=True,
                )
                session.add(tenant)
                session.flush()
                # The mock ad server the tenant runs, as every tenant production creates has one.
                seed_ad_server_record(session, tenant)
                session.commit()

    def remove_ad_server_record(self, tenant_id: str | None = None) -> None:
        """*tenant_id* (this env's tenant by default) has no ``adapter_config`` record: no ad server chosen.

        Another tenant is one this env seeded for the scenario, so nothing restores its record.
        """
        from tests.factories.core import delete_adapter_config

        if tenant_id is None:
            super().remove_ad_server_record()
            return
        with self._seeding(tenant_id) as (session, tenant):
            delete_adapter_config(session, tenant.tenant_id)

    def _cleanup_accounts(self) -> None:
        """Remove the accounts THIS env created, by id.

        Deliberately id-scoped rather than "everything in the tenant". A
        tenant-wide DELETE deadlocks: the integration tests pair this env with
        ``AccountSyncEnv``, whose session still holds an open transaction on
        those rows when this one exits first, so the DELETE blocks on its locks
        and the suite hangs rather than fails. Ids also keep this env from
        deleting rows another env owns.

        ``_created_account_ids`` covers both ways a row appears: seeded through
        ``create_account`` and created by POSTing the real admin form (recorded
        in ``post_create``). A form-created row surviving the scenario OCCUPIES its
        natural key, so the next scenario creating the same brand+operator would be
        refused by a collision it did not cause.
        """
        if not self._created_account_ids:
            return
        with get_db_session() as session:
            session.execute(
                delete(Account).where(
                    Account.tenant_id == self._tenant_id,
                    Account.account_id.in_(self._created_account_ids),
                )
            )
            session.commit()
        self._created_account_ids.clear()

    def _account_ids_in_tenant(self) -> set[str]:
        """Committed account ids for this tenant.

        A read, so it never blocks on another env's uncommitted writes — and by
        the same token it does not see them, which is what keeps ``post_create``
        from claiming rows this env did not create.
        """
        from sqlalchemy import select

        with get_db_session() as session:
            return set(session.scalars(select(Account.account_id).where(Account.tenant_id == self._tenant_id)).all())

    # ── API callers, the business-rules fetch, sync jobs (BR-ADMIN-UNEXPECTED-ERRORS) ──

    def seed_tenant(
        self, *, gam: bool = False, adapter_type: str | None = "mock", settings: Any = None, **columns: Any
    ) -> str:
        """Store a tenant of its own, for a scenario whose fault or write must not reach the shared one.

        With *gam*, the tenant is onboarded to Google Ad Manager (:meth:`onboard_gam`), so the
        sync API builds its adapter without calling Google. *adapter_type* is the type of the
        tenant's ``adapter_config`` record, with that adapter's defaults or *settings* (its
        ``Settings``); ``None`` is a tenant that has chosen none (no record), and an id no adapter
        has is a record naming it. *columns* are further ``Tenant`` columns.
        Returns the tenant id.
        """
        import uuid

        from src.adapters import ADAPTERS
        from tests.factories import AdapterConfigFactory, TenantFactory

        tenant_id = f"bdd_admin_{uuid.uuid4().hex[:10]}"
        module = ADAPTERS.get(adapter_type) if adapter_type is not None else None
        with self._factory_session():
            tenant = TenantFactory(
                tenant_id=tenant_id,
                virtual_host=f"{tenant_id.replace('_', '-')}.example.com",
                ad_server=(settings or module.Settings()) if module is not None else None,
                **columns,
            )
            if adapter_type is not None and module is None:
                AdapterConfigFactory(tenant=tenant, adapter_type=adapter_type)
        if gam:
            self.onboard_gam(tenant_id=tenant_id)
        return tenant_id

    def open_landing_page(self, tenant_id: str) -> AdminResponse:
        """A visitor opens *tenant_id*'s public landing page, at the host the tenant declares."""
        with self._seeding(tenant_id) as (_, tenant):
            host = tenant.virtual_host
        return self.client.get_landing_page(host)

    def delete_tenant_by_management_api(self, tenant_id: str) -> AdminResponse:
        """DELETE *tenant_id* through the tenant management API as curl does: no body and ``Accept: */*``."""
        return self.client.request(
            "delete",
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            headers={
                "Accept": "*/*",
                "X-Tenant-Management-API-Key": self._stored_api_key("tenant_management_api_key"),
            },
        )

    def post_business_rules_by_fetch(self, form_data: dict[str, str]) -> AdminResponse:
        """POST the business-rules form as the settings page's script does: its FormData through ``fetch()``."""
        return self.client.request(
            "post",
            f"/tenant/{self._tenant_id}/settings/business-rules",
            data=form_data,
            headers={"Accept": "*/*", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"},
        )

    def trigger_sync_by_api(self, tenant_id: str, body: dict[str, Any]) -> AdminResponse:
        """POST *body* to the sync API's trigger for *tenant_id*, as its scripted callers do."""
        return self.client.request(
            "post", f"/api/sync/trigger/{tenant_id}", json=body, headers={"X-API-Key": self._stored_api_key("api_key")}
        )

    def sync_history_by_api(self, tenant_id: str) -> AdminResponse:
        """GET the sync API's history of *tenant_id*: the sync jobs recorded for it, newest first."""
        return self.client.request(
            "get", f"/api/sync/history/{tenant_id}", headers={"X-API-Key": self._stored_api_key("api_key")}
        )

    def sync_tenants_by_api(self) -> AdminResponse:
        """GET the sync API's list of the tenants it syncs, as its scripted callers do."""
        return self.client.request("get", "/api/sync/tenants", headers={"X-API-Key": self._stored_api_key("api_key")})

    def sync_stats_by_api(self) -> AdminResponse:
        """GET the sync API's statistics, whose ``stale_tenants`` lists the tenants due a sync."""
        return self.client.request("get", "/api/sync/stats", headers={"X-API-Key": self._stored_api_key("api_key")})

    @realize_e2e(_ORDERS_SYNC_COMPLETES_IN_PROCESS_ONLY)
    def complete_orders_sync(self, tenant_id: str, *, by_sync_api: bool) -> AdminResponse:
        """*tenant_id*'s orders sync, run to completion on the stand-in network: by the sync API, or by
        the orders browser's script."""
        if by_sync_api:
            return self.sync_orders_by_api(tenant_id)
        return self.fetch("post", f"/api/tenant/{tenant_id}/sync/orders", {})

    @realize_e2e(_ORDERS_SYNC_COMPLETES_IN_PROCESS_ONLY)
    def complete_full_sync(self, tenant_id: str) -> AdminResponse:
        """*tenant_id*'s full sync, the inventory and then the orders, run to completion by the sync API
        on the stand-in network."""
        return self.trigger_sync_by_api(tenant_id, {"sync_type": "full", "force": True})

    @realize_e2e(_ORDERS_SYNC_COMPLETES_IN_PROCESS_ONLY)
    def hold_gam_order(self, *, order_id: str, line_item_id: str) -> None:
        """The stand-in network holds the approved order *order_id*, with the one standard line item *line_item_id*."""
        from tests.helpers.gam_client import SoapObject

        self._gam_stand_in.orders.append(SoapObject(id=int(order_id), name=f"Order {order_id}", status="APPROVED"))
        self._gam_stand_in.line_items.append(
            SoapObject(
                id=int(line_item_id),
                orderId=int(order_id),
                name=f"Line item {line_item_id}",
                status="READY",
                lineItemType="STANDARD",
            )
        )

    def sync_orders_by_api(self, tenant_id: str) -> AdminResponse:
        """POST the sync API's orders sync for *tenant_id*, as its scripted callers do."""
        return self.client.request(
            "post",
            f"/api/sync/tenant/{tenant_id}/orders/sync",
            json={},
            headers={"X-API-Key": self._stored_api_key("api_key")},
        )

    def open_page(self, path: str) -> AdminResponse:
        """GET *path* as a browser opens a page from its address bar, so it names no page to go back to."""
        return self.client.request("get", path)

    def order_by_api(self, tenant_id: str, order_id: str) -> AdminResponse:
        """GET the stored order *order_id* of *tenant_id*, with its stored line items, from the sync API."""
        return self.client.request(
            "get",
            f"/api/sync/tenant/{tenant_id}/orders/{order_id}",
            headers={"X-API-Key": self._stored_api_key("api_key")},
        )

    def sync_status_by_api(self, sync_id: str) -> AdminResponse:
        """GET the sync job *sync_id* from the sync API's status route."""
        return self.client.request(
            "get", f"/api/sync/status/{sync_id}", headers={"X-API-Key": self._stored_api_key("api_key")}
        )

    def fetch_tenant_route(self, tenant_id: str, path: str, body: dict[str, Any] | None = None) -> AdminResponse:
        """POST *body* (none: ``{}``) to *tenant_id*'s ``/tenant/<id>/<path>``, as its page's script does with fetch()."""
        return self.fetch("post", f"/tenant/{tenant_id}/{path}", body or {})

    def fetch(self, method: str, path: str, body: dict[str, Any] | None = None) -> AdminResponse:
        """Send *method* to *path* as a page's script does with fetch(): *body* as JSON, if any, and ``Accept: */*``."""
        return self.client.request(method, path, json=body, headers={"Accept": "*/*"})

    # ── Media buy approval (BR-ADMIN-OPERATOR-REFUSALS) ──

    @contextmanager
    def _approval_seeding(self) -> Iterator[Session]:
        """A session of its own for the factories, committed when the block exits.

        Not :meth:`_factory_session`: ``seed_pending_buy`` writes the approval step through
        ``ContextManager``, which opens ``get_db_session()``, and that exit closes the
        thread-scoped session :meth:`_factory_session` would still be writing through.
        """
        from src.core.database.database_session import get_engine

        session = Session(bind=get_engine())
        try:
            with bind_factories_to_session(session):
                yield session
                session.commit()
        finally:
            session.close()

    def seed_media_buy_awaiting_approval(
        self, *, accepted_image_size: tuple[int, int] | None = None
    ) -> PendingApproval:
        """A tenant of its own on the mock ad server, holding a media buy that awaits the seller's approval.

        With *accepted_image_size*, the buy's product also publishes an image format option
        accepting only that size (formats/canonical/image.json ``sizes``), and the package is
        booked on the product with that option: the approval checks a creative against the
        contract the package was booked on (``format_resolver.booked_format_contract``).
        Returns the seeded rows' ids (``seed_pending_buy``), read while their session is open:
        the rows detach when it closes.
        """
        from tests.factories.media_buy import booked_on
        from tests.helpers.media_buy_approval import seed_pending_buy

        with self._approval_seeding() as session:
            seeded = seed_pending_buy(starts_in_days=7)
            if accepted_image_size is not None:
                (package,) = seeded.media_buy.packages
                product = session.get(Product, (seeded.tenant_id, package.package_config["product_id"]))
                assert product is not None, "the seeded buy names no stored product"
                width, height = accepted_image_size
                option = {
                    "format_option_id": f"image_{width}x{height}",
                    "format_kind": "image",
                    "params": {"sizes": [{"width": width, "height": height}]},
                }
                product.format_options = [*(product.format_options or []), option]
                package.package_config = booked_on(package.package_config, product)
            pending = PendingApproval(seeded.tenant_id, seeded.media_buy_id, seeded.context_id, seeded.step_id)
        return pending

    def assign_image_creative_to_pending_buy(
        self, pending: PendingApproval, creative_id: str, *, size: tuple[int, int]
    ) -> None:
        """Store the buyer's approved canonical image creative *creative_id* at *size*, assigned to the buy's package."""
        from tests.factories import CreativeAssignmentFactory, CreativeFactory
        from tests.factories.creative_asset import build_assets, image_spec

        width, height = size
        with self._approval_seeding() as session:
            media_buy = session.get(MediaBuy, pending.media_buy_id)
            assert media_buy is not None, f"no media buy {pending.media_buy_id!r}"
            creative = CreativeFactory(
                tenant=media_buy.tenant,
                principal=media_buy.principal,
                creative_id=creative_id,
                status="approved",
                canonical_kind="image",
                data={
                    "assets": build_assets(
                        image_spec(
                            "image_main", url=f"https://cdn.example.com/{creative_id}.png", width=width, height=height
                        )
                    )
                },
            )
            CreativeAssignmentFactory(creative=creative, media_buy=media_buy)

    def fail_ad_server_creation(self, tenant_id: str) -> None:
        """The mock ad server of *tenant_id* fails every media buy it is asked to create.

        Through the row the live server's mock adapter reads its injected behavior from (the
        mock's settings, ``test_behavior``), so both admin transports reach the same failure.
        """
        from src.adapters import mock
        from tests.factories import AdapterConfigFactory

        with self._approval_seeding() as session:
            tenant = session.get(Tenant, tenant_id)
            assert tenant is not None, f"no tenant {tenant_id!r}"
            AdapterConfigFactory(tenant=tenant, adapter_type=mock.ID, settings=_failing_mock(fail_on_create=True))

    def fail_ad_server_delivery(self) -> None:
        """This tenant's mock ad server fails every delivery read, as :meth:`fail_ad_server_creation` fails creation.

        Through the record, so both admin transports reach the same failure; the record is put
        back when the env exits (:meth:`run_ad_server`).
        """
        from src.adapters import mock

        self.run_ad_server(mock.ID, _failing_mock(fail_on_delivery=True))

    def approve_workflow_step(self, pending: PendingApproval) -> AdminResponse:
        """Approve the buy's approval step as the workflow review page's script does with fetch()."""
        return self.fetch_tenant_route(
            pending.tenant_id, f"workflows/{pending.context_id}/steps/{pending.step_id}/approve"
        )

    def media_buy_status(self, media_buy_id: str) -> str:
        """The stored status of *media_buy_id*, read fresh."""
        with get_db_session() as session:
            media_buy = session.get(MediaBuy, media_buy_id)
            assert media_buy is not None, f"no media buy {media_buy_id!r}"
            return str(media_buy.status)

    def open_admin_home(self) -> AdminResponse:
        """GET ``/admin/``, the page a sign-in lands on."""
        return self.client.request("get", "/admin/")

    def open_tenant_settings(self) -> AdminResponse:
        """GET this env's tenant's settings page, as a browser opens it."""
        return self.client.request("get", f"/tenant/{self._tenant_id}/settings")

    def open_tenant_page(self, path: str) -> AdminResponse:
        """GET this env's tenant's page at *path* ("" is its dashboard) as a browser opens it from no page: its headers, no ``Referer``."""
        from tests.harness.admin_client import BROWSER_PAGE_HEADERS

        return self.client.request("get", f"/tenant/{self._tenant_id}{path}", headers=dict(BROWSER_PAGE_HEADERS))

    def submit_tenant_form(self, tenant_id: str, path: str, form_data: dict[str, str]) -> AdminResponse:
        """POST *form_data* to *tenant_id*'s ``/tenant/<id>/<path>`` as a browser's form post from no page."""
        return self.client.submit(f"/tenant/{tenant_id}/{path}", form_data)

    def authorized_domains_of(self, tenant_id: str) -> list[str]:
        """The domains *tenant_id* authorizes, as stored."""
        with get_db_session() as session:
            tenant = session.get(Tenant, tenant_id)
            assert tenant is not None, f"no tenant {tenant_id!r}"
            return list(tenant.authorized_domains)

    def post_ai_connection_test(self, body: Any) -> AdminResponse:
        """POST *body* as JSON to this tenant's AI connection test, as the settings page does with fetch()."""
        return self.client.request("post", f"/tenant/{self._tenant_id}/settings/ai/test", json=body)

    def script_ai_connection_test(self, entry: dict[str, Any]) -> str:
        """A fresh Gemini API key whose connection-test call the scripted model answers with *entry*.

        *entry* is a script entry of ``tests/e2e/scripted_llm_origin_service.py``, such as
        ``{"fail_status": 429}``. Production builds its real Gemini model and calls the origin
        the server's ``GOOGLE_GEMINI_BASE_URL`` names: over e2e the compose ``scripted-llm``
        service; in this process an origin of this env's own, which the variable is pointed at
        until ``__exit__``. Nothing in ``src/`` is replaced.
        """
        import uuid

        from tests.e2e._scripted_llm import install_script, scripted_llm_origin

        origin = scripted_llm_origin() if self._mode == "e2e" else self._in_process_llm_origin()
        api_key = f"bdd-admin-ai-{uuid.uuid4().hex[:12]}"
        install_script(api_key, origin=origin, connection_test=entry)
        return api_key

    def _in_process_llm_origin(self) -> str:
        """This env's scripted model origin, started on first use, with ``GOOGLE_GEMINI_BASE_URL`` naming it."""
        if self._llm_origin is None:
            import os
            from unittest.mock import patch

            from tests.e2e.scripted_llm_origin_service import run_scripted_llm_origin

            self._llm_origin = self._in_process_cleanups.enter_context(
                run_scripted_llm_origin(host="127.0.0.1", port=0)
            )
            self._in_process_cleanups.enter_context(
                patch.dict(os.environ, {"GOOGLE_GEMINI_BASE_URL": self._llm_origin})
            )
        return self._llm_origin

    def _gam_refusal_of_configured_network(self, **network_answers: Any) -> None:
        """Google itself gives the one refusal a tenant onboarded with the configured key gets.

        The tenant's network code (``onboard_gam``'s) is no network the configured key can
        reach, so Google refuses the network lookup with :data:`_CONFIGURED_GAM_REFUSAL`.
        Any other answer has no realization here.
        """
        from tests.harness._realize import E2EUnsupportedSetup
        from tests.harness.gam_network import configured_network

        configured_network()
        if network_answers != _CONFIGURED_GAM_REFUSAL:
            raise E2EUnsupportedSetup(
                f"the configured GAM network answers only {_CONFIGURED_GAM_REFUSAL!r} for the tenant's "
                f"network code, not {network_answers!r}"
            )

    @realize_e2e(_gam_refusal_of_configured_network)
    def serve_gam_network(self, **network_answers: Any) -> None:
        """Every GAM client the admin app builds is one stand-in network, until ``__exit__``.

        The stand-in is ``stub_gam_client``, patched where ``GamSellerMixin`` patches it;
        *network_answers* are its keywords.
        """
        from unittest.mock import patch

        from tests.harness.gam import GAM_CLIENT_PATCH, stand_in_retry_wait
        from tests.helpers.gam_client import stub_gam_client

        client = stub_gam_client(**network_answers)
        self._gam_stand_in = client
        self._in_process_cleanups.enter_context(patch(GAM_CLIENT_PATCH["gam_client"], return_value=client))
        self._in_process_cleanups.callback(stand_in_retry_wait().undo)

    @realize_e2e(
        e2e_unsupported(
            "a real network keeps no record of the calls it was asked to answer, only of the state they left"
        )
    )
    def gam_actions_performed(self, service: str, method: str) -> list[Any]:
        """Every call the admin app made to the stand-in GAM network's ``service.method``, in order, as ``call.args``."""
        from tests.helpers.gam_client import calls_to

        return calls_to(self._gam_stand_in, service, method)

    # FIXME(#2755): realize the OAuth client on e2e from GAM_SUITE_OAUTH_* settings.
    @realize_e2e(_NO_GAM_OAUTH_CLIENT_ON_E2E)
    def serve_gam_oauth_client(self) -> None:
        """The deployment has a GAM OAuth client, and Google accepts every refresh token for it, until ``__exit__``.

        Injects the client id and secret into this process's settings and stands in for
        googleads' ``GoogleRefreshTokenClient``, so ``Refresh()`` calls nobody. The injection
        composes the app first, so a later first import of ``src.app`` cannot replace the
        settings and drop the client.
        """
        from unittest.mock import patch

        import pytest

        from tests.helpers.settings_injection import inject_auth

        oauth_client = pytest.MonkeyPatch()
        self._in_process_cleanups.callback(oauth_client.undo)
        inject_auth(
            oauth_client,
            gam_oauth_client_id="bdd-gam-oauth-client.apps.googleusercontent.com",
            gam_oauth_client_secret="GOCSPX-bdd-gam-oauth-client-secret",
        )
        self._gam_refresh_token_client = self._in_process_cleanups.enter_context(
            patch("googleads.oauth2.GoogleRefreshTokenClient")
        )

    @realize_e2e(_NO_GAM_OAUTH_CLIENT_ON_E2E)
    def reject_gam_refresh_tokens(self) -> None:
        """Google rejects every refresh token the stand-in OAuth client exchanges, as it does a mistyped or revoked one.

        Follows :meth:`serve_gam_oauth_client`. ``Refresh()`` raises what google-auth raises
        for that answer: ``RefreshError`` with Google's ``invalid_grant``.
        """
        from google.auth.exceptions import RefreshError

        refresh = self._gam_refresh_token_client.return_value.Refresh
        refresh.side_effect = RefreshError("invalid_grant: Token has been expired or revoked.")
