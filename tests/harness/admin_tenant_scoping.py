"""Admin tenant-scoping harness for the routes of prebid/salesagent#2203 and #2204.

Drives ``GET /api/tenant/<tenant_id>/revenue-chart``, ``GET /api/tenant/<tenant_id>/products``,
``GET /api/tenant/<tenant_id>/products/suggestions``, ``GET,POST /tenant/<tenant_id>/policy/rules``
and ``POST /auth/oidc/test/<tenant_id>`` (#2203), the six GAM reporting routes of
``src/admin/blueprints/gam_reporting_api.py`` (#2204), ``GET /tenant/<tenant_id>/media-buys``,
which names products from the tenant's own catalogue, the Policy page with the admin-only
``POST /tenant/<tenant_id>/policy/update`` that saves it (#2692), the five inventory views
that read the tenant's synced GAM inventory (``GET /tenant/<tenant_id>/check-inventory-sync``,
``GET /api/tenant/<tenant_id>/sync-status``, ``GET /api/tenant/<tenant_id>/targeting/all``,
``GET /api/tenant/<tenant_id>/inventory/tree`` and ``GET /api/tenant/<tenant_id>/inventory-stats``),
with the inventory picker's ``GET /api/tenant/<tenant_id>/inventory-list``, and, for #2293, the
tenant's form pages over ``HEAD``, the deployment's create tenant page, the two pages that render the
dashboard with the GAM reporting page their Reports link opens, and the creative review page
with the media buy page its campaign links open, on the two admin transports ``AdminAccountEnv``
already provides — Flask ``test_client`` (integration) and ``requests.Session`` against the
Docker stack (e2e) — and seeds the tenants, memberships, catalogue, media buys and synced
inventory the scenarios grade.

Subclasses ``AdminAccountEnv`` rather than extracting a base: the transport plumbing is
inherited unchanged, and the harness lifecycle guard
(``tests/harness/test_harness_base.py::test_harness_envs_define_no_enter_exit``) pins the
one hand-rolled ``__enter__``/``__exit__`` home to ``AdminAccountEnv``, so a second admin
env inherits that lifecycle instead of restating it.

The caller's session is STATED on both transports (``AdminClient.state_session``), with the
keys the deployment's own (Google) sign-in writes for a caller who is not a super admin
(``member_session_payload(..., auth_method=None)``): ``user`` as a bare email and a HOME
tenant that is never the target. Not an OIDC session: a sign-in
through a tenant's own SSO is bound to that tenant and reaches no other, so it would be
refused on the target before its membership row was ever read. ``require_tenant_access`` therefore takes its real branch, and the target tenant's
``User`` row is the only thing that decides the outcome: whether it exists, whether it is
active, and the role it holds. A refusal of that session is the decorator's membership or
role check, on the same branch in-process as on the stack.

The contract itself is stated once, in ``tests/bdd/features/BR-ADMIN-TENANT-SCOPING.feature``,
and runs on both transports through the ``admin-tenant-scoping`` row of ``ENV_ROUTES`` in
tests/bdd/conftest.py. The step definitions in tests/bdd/steps/domain/admin_tenant_scoping.py
read the redirect table, the buy's budget and the expected-body builders from this module;
seeding and read-backs are methods of the env.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from src.core.database.database_session import get_db_session
from src.core.database.models import Account, CreativeAgent, MediaBuy, Principal, SignalsAgent, Tenant, UserRole
from src.core.database.repositories.tenant_lookup import TenantLookupRepository
from src.services.default_products import get_default_products
from tests.factories import (
    AccountFactory,
    AdapterConfigFactory,
    CreativeAgentFactory,
    CreativeAssignmentFactory,
    CreativeFactory,
    GAMInventoryFactory,
    MediaBuyFactory,
    ProductFactory,
    SignalsAgentFactory,
    SyncJobFactory,
    TenantFactory,
    UserFactory,
)
from tests.factories.mint import mint_id
from tests.harness.admin_accounts import AdminAccountEnv
from tests.harness.admin_client import AdminResponse
from tests.helpers.admin_session import admin_session_payload, member_session_payload, no_configured_super_admins
from tests.utils.database_helpers import bound_factory_session, delete_tenant, tenant_row_counts, tenant_rows

#: The identity the scenarios log in as: a tenant user, never a super admin. Both transports
#: use the same address so they grade identical ``User`` rows.
MEMBER_EMAIL = "test_tenant_user@example.com"
#: Somebody else, who IS an active member of the target tenant in every scenario. Without
#: this row a lookup that forgot the caller's email would still find nobody, and a refusal
#: would prove nothing about whose membership was checked.
OTHER_MEMBER_EMAIL = "target_tenant_member@example.com"
#: The role a caller's active row in the target tenant holds unless the scenario names
#: another: the least one that may send every method the four routes of #2203 serve,
#: because ``role_permits`` asks ``manager`` for a write. The OIDC test route asks for
#: ``admin``, so T-ADMIN-SCOPE-011 and T-ADMIN-SCOPE-012 name the role they seed.
MEMBER_ROLE = UserRole.MANAGER
#: The role of a row the membership lookup must not match: the other member of the target
#: tenant, the caller's row in another tenant, and the caller's inactive row in the target.
#: ``admin`` passes the role check of every route in ``ROUTES``, so a lookup that matched
#: one of these rows would let the caller in and the refusal scenario would fail. Under a
#: lower role the OIDC test route's role check would refuse in the lookup's place.
NON_MATCHING_ROW_ROLE = UserRole.ADMIN
ACTIVE_BUY_BUDGET = Decimal("1500.00")
#: Any numeric id passes ``validate_numeric_id``; the handlers stop before they would use it.
GAM_ADVERTISER_ID = "12345"


class TenantScopedRoute(NamedTuple):
    path: str
    methods: tuple[str, ...]
    #: The form a POST to the route carries; an empty one when the route names none.
    form: Mapping[str, str] | None = None


#: Every field of the Policy page's form, filled in as an operator saves it: both checks on,
#: and each list differing from the baseline the page offers a tenant with no saved policy,
#: so a page showing these values is showing the saved policy. Each list is one entry per
#: line, which is how the page renders a list back into its textarea.
POLICY_FORM: dict[str, str] = {
    "enabled": "on",
    "require_manual_review": "on",
    "prohibited_advertisers": "blocked.example\ncompetitor.example",
    "prohibited_categories": "gambling",
    "prohibited_tactics": "false urgency",
    "default_prohibited_categories": "illegal_content\nhate_speech",
    "default_prohibited_tactics": "impersonation",
}


_GAM_API = "/api/tenant/{tenant_id}"
_TENANT = "/tenant/{tenant_id}"
#: What a form page serves: GET renders the form, POST submits it, and Flask answers HEAD as GET.
_FORM_METHODS = ("GET", "HEAD", "POST")

#: The routes the scenarios send to, keyed by the name the Gherkin uses.
ROUTES: dict[str, TenantScopedRoute] = {
    "revenue chart API": TenantScopedRoute("/api/tenant/{tenant_id}/revenue-chart", ("GET",)),
    "products API": TenantScopedRoute("/api/tenant/{tenant_id}/products", ("GET",)),
    "product suggestions API": TenantScopedRoute("/api/tenant/{tenant_id}/products/suggestions", ("GET",)),
    "policy rules page": TenantScopedRoute("/tenant/{tenant_id}/policy/rules", ("GET", "POST")),
    "OIDC test page": TenantScopedRoute("/auth/oidc/test/{tenant_id}", ("POST",)),
    "GAM reporting API": TenantScopedRoute(f"{_GAM_API}/gam/reporting", ("GET",)),
    "GAM advertiser summary API": TenantScopedRoute(
        f"{_GAM_API}/gam/reporting/advertiser/{{advertiser_id}}/summary", ("GET",)
    ),
    "GAM principal reporting API": TenantScopedRoute(f"{_GAM_API}/principals/{{principal_id}}/gam/reporting", ("GET",)),
    "GAM country breakdown API": TenantScopedRoute(f"{_GAM_API}/gam/reporting/countries", ("GET",)),
    "GAM ad unit breakdown API": TenantScopedRoute(f"{_GAM_API}/gam/reporting/ad-units", ("GET",)),
    "GAM principal summary API": TenantScopedRoute(
        f"{_GAM_API}/principals/{{principal_id}}/gam/reporting/summary", ("GET",)
    ),
    "media buys page": TenantScopedRoute("/tenant/{tenant_id}/media-buys", ("GET",)),
    "policy page": TenantScopedRoute("/tenant/{tenant_id}/policy/", ("GET",)),
    "policy update route": TenantScopedRoute("/tenant/{tenant_id}/policy/update", ("POST",), POLICY_FORM),
    "inventory sync check": TenantScopedRoute("/tenant/{tenant_id}/check-inventory-sync", ("GET",)),
    "sync status API": TenantScopedRoute("/api/tenant/{tenant_id}/sync-status", ("GET",)),
    "targeting data API": TenantScopedRoute("/api/tenant/{tenant_id}/targeting/all", ("GET",)),
    "inventory tree API": TenantScopedRoute("/api/tenant/{tenant_id}/inventory/tree", ("GET",)),
    "inventory stats API": TenantScopedRoute("/api/tenant/{tenant_id}/inventory-stats", ("GET",)),
    "inventory list API": TenantScopedRoute("/api/tenant/{tenant_id}/inventory-list", ("GET",)),
    # The two pages that render the dashboard template, and the page its Reports link opens.
    "dashboard": TenantScopedRoute(_TENANT, ("GET",)),
    "advertisers page": TenantScopedRoute(f"{_TENANT}/principals", ("GET",)),
    "GAM reporting page": TenantScopedRoute(f"{_TENANT}/reporting", ("GET",)),
    # The page that lists each creative's campaigns, and the page a campaign link opens.
    "creative review page": TenantScopedRoute(f"{_TENANT}/creatives/review", ("GET",)),
    "media buy page": TenantScopedRoute(f"{_TENANT}/media-buy/{{media_buy_id}}", ("GET",)),
    # The tenant's form pages (#2293). The edit forms open a row ``seed_form_rows`` adds.
    "create account form": TenantScopedRoute(f"{_TENANT}/accounts/create", _FORM_METHODS),
    "edit account form": TenantScopedRoute(f"{_TENANT}/accounts/{{account_id}}/edit", _FORM_METHODS),
    "create advertiser form": TenantScopedRoute(f"{_TENANT}/principals/create", _FORM_METHODS),
    "edit advertiser form": TenantScopedRoute(f"{_TENANT}/principals/{{principal_id}}/edit", _FORM_METHODS),
    "create creative agent form": TenantScopedRoute(f"{_TENANT}/creative-agents/add", _FORM_METHODS),
    "edit creative agent form": TenantScopedRoute(
        f"{_TENANT}/creative-agents/{{creative_agent_id}}/edit", _FORM_METHODS
    ),
    "create signals agent form": TenantScopedRoute(f"{_TENANT}/signals-agents/add", _FORM_METHODS),
    "edit signals agent form": TenantScopedRoute(f"{_TENANT}/signals-agents/{{signals_agent_id}}/edit", _FORM_METHODS),
}

#: The tables the form pages write: every column of the tenant's rows in them is part of its state.
FORM_MODELS = (Tenant, Account, Principal, CreativeAgent, SignalsAgent)

#: Where a scenario may say a route redirected to, keyed by the name the Gherkin uses. The
#: login page is the TENANT's, not the generic ``/login`` ``require_auth`` sends to; the
#: policy page is where ``policy.rules`` sends an authorized member, and the settings page
#: is where ``oidc.test_initiate`` sends one when the tenant has no OIDC configuration.
REDIRECTS: dict[str, str] = {
    "login page": "/tenant/{tenant_id}/login",
    "policy page": "/tenant/{tenant_id}/policy/",
    "settings page": "/tenant/{tenant_id}/settings",
}


class TargetTenant(NamedTuple):
    tenant_id: str
    principal_id: str
    principal_name: str
    products_payload: list[dict[str, str]]
    media_buy_id: str
    #: The product id the buy's request packages name: one the tenant's own catalogue does not hold.
    media_buy_product_id: str


class TenantState(NamedTuple):
    """What a request can change for a tenant: how many rows it holds per table, and the rows its forms write."""

    row_counts: dict[str, int]
    #: Every column of the tenant's rows in ``FORM_MODELS``; the tenant row carries its advertising policy.
    form_rows: tuple[list[tuple[Any, ...]], ...]


def _seed_member(tenant: Tenant, email: str, *, role: UserRole, is_active: bool = True) -> None:
    """A ``User`` row for *email* in *tenant*, holding *role*. Call it inside a session the factories are bound to."""
    UserFactory(tenant=tenant, user_id=mint_id("user"), email=email, role=role, is_active=is_active)


def redirect_path(response: AdminResponse) -> str:
    """Path of a redirect's Location, without the ``next`` query the login page carries."""
    return urlsplit(response.headers["Location"]).path


#: The order today's handler emits get_default_products() in when no query parameters are
#: sent (sorted by industry-specificity, average CPM, then format count). Pinned as a literal
#: so the expectation does not re-implement the sort it grades.
_DEFAULT_SUGGESTION_ORDER = (
    "run_of_site_display",
    "contextual_display",
    "video_preroll",
    "native_infeed",
    "mobile_interstitial",
    "homepage_takeover",
)


def expected_suggestions_body(existing_ids: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Today's body of ``GET .../products/suggestions`` with no query parameters.

    *existing_ids* are the default product ids the tenant's catalogue holds: each of them is
    marked ``already_exists``, and every other suggestion is new. With none, the catalogue
    shares no id with the default products (the seeded product id is unique). Every
    suggestion is industry-neutral and unboosted either way.
    """
    by_id = {product["product_id"]: product for product in get_default_products()}
    assert set(by_id) == set(_DEFAULT_SUGGESTION_ORDER), sorted(by_id)
    assert existing_ids <= set(by_id), f"not a default product id: {sorted(existing_ids - set(by_id))}"
    suggestions = [
        {
            **by_id[product_id],
            "already_exists": product_id in existing_ids,
            "is_industry_specific": False,
            "match_score": 100,
        }
        for product_id in _DEFAULT_SUGGESTION_ORDER
    ]
    return {
        "suggestions": suggestions,
        "total_count": len(suggestions),
        "criteria": {"industry": None, "delivery_type": None, "max_cpm": None, "formats": []},
    }


# ── Synced GAM inventory ─────────────────────────────────────────────────
#
# The five inventory views read the tenant's synced copy of its Google Ad Manager inventory
# (``gam_inventory``), and the sync status reads its sync jobs (``sync_jobs``) too. The rows
# seeded below and the bodies the views answer over them are pinned side by side, the bodies
# as literals, so an expectation does not re-implement the count it grades. A time is written
# as the views write it: ``isoformat()`` of the UTC time PostgreSQL returns, ``+00:00``.

#: When the target tenant's latest inventory sync ran.
LATEST_SYNC = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
_DAY = timedelta(days=1)


class SyncedItem(NamedTuple):
    """One row of synced GAM inventory: the columns ``GAMInventoryFactory`` is given for it."""

    inventory_type: str
    inventory_id: str
    name: str
    status: str
    created_at: datetime
    last_synced: datetime
    path: list[str]
    inventory_metadata: dict[str, Any]


def _days_before_latest_sync(days: int) -> datetime:
    """*days* days before ``LATEST_SYNC``; after it when *days* is negative."""
    return LATEST_SYNC - days * _DAY


def _ad_unit(
    inventory_id: str,
    name: str,
    status: str,
    *,
    created: int,
    synced: int,
    parent: str | None = None,
    path: list[str] | None = None,
    has_children: bool = False,
) -> SyncedItem:
    """An ad unit of one leaderboard size, *created* and last *synced* that many days before ``LATEST_SYNC``.

    Its metadata is what the sync stores for an ad unit and the inventory tree reads.
    """
    metadata = {
        "ad_unit_code": inventory_id.removeprefix("au_"),
        "parent_id": parent,
        "has_children": has_children,
        "sizes": [{"width": 728, "height": 90}],
    }
    created_at, last_synced = _days_before_latest_sync(created), _days_before_latest_sync(synced)
    return SyncedItem("ad_unit", inventory_id, name, status, created_at, last_synced, path or [name], metadata)


def _item(inventory_type: str, inventory_id: str, name: str, status: str, synced: int, **metadata: Any) -> SyncedItem:
    """An item that is not an ad unit, created a month before ``LATEST_SYNC`` and last *synced* days before it."""
    created_at, last_synced = _days_before_latest_sync(30), _days_before_latest_sync(synced)
    return SyncedItem(inventory_type, inventory_id, name, status, created_at, last_synced, [name], metadata)


#: The target tenant's synced inventory: every type the views count, in three statuses. The
#: latest sync synced every ad unit but the STALE one, which is the newest item of all: created,
#: and last synced, the day before, and not found in GAM since. Each later type was last synced
#: a day before the type above it, and its STALE item two days before that.
SYNCED_INVENTORY: tuple[SyncedItem, ...] = (
    _ad_unit("au_homepage", "Homepage", "ACTIVE", created=30, synced=0, has_children=True),
    _ad_unit(
        "au_homepage_top",
        "Top Banner",
        "ACTIVE",
        created=30,
        synced=0,
        parent="au_homepage",
        path=["Homepage", "Top Banner"],
    ),
    _ad_unit("au_archive", "Archive", "INACTIVE", created=20, synced=0),
    _ad_unit("au_microsite", "Microsite", "STALE", created=1, synced=1),
    _item("placement", "pl_sports", "Sports Package", "ACTIVE", 1, description="Every sports ad unit"),
    _item("placement", "pl_seasonal", "Seasonal Package", "INACTIVE", 1, description="Holiday campaigns"),
    _item("placement", "pl_retired", "Retired Package", "STALE", 3, description="Removed from GAM"),
    _item("label", "lb_family", "Family Safe", "ACTIVE", 2, description="Safe for a family audience"),
    _item("label", "lb_political", "Political", "INACTIVE", 2, description="Political advertising"),
    _item("label", "lb_legacy", "Legacy", "STALE", 4, description="Removed from GAM"),
    _item("custom_targeting_key", "ck_section", "section", "ACTIVE", 3, display_name="Section", type="PREDEFINED"),
    _item("custom_targeting_key", "ck_campaign", "campaign", "INACTIVE", 3, display_name="Campaign", type="FREEFORM"),
    _item("custom_targeting_key", "ck_legacy", "legacy_key", "STALE", 5, display_name="Legacy key", type="FREEFORM"),
    _item("audience_segment", "as_sports_fans", "Sports Fans", "ACTIVE", 4, type="FIRST_PARTY", size=120000),
    _item("audience_segment", "as_auto_intenders", "Auto Intenders", "INACTIVE", 4, type="THIRD_PARTY", size=50000),
    _item("audience_segment", "as_lapsed", "Lapsed Visitors", "STALE", 6, type="FIRST_PARTY", size=3000),
)

#: Another tenant's inventory, created and synced a day after the target tenant's latest sync:
#: an ACTIVE root ad unit under the GAM id the target tenant's Homepage has, an ACTIVE child of
#: it, and a STALE label. A read that lost its tenant condition would answer these beside the
#: target tenant's own: the root wherever Homepage is read by its id or as a root, and the
#: child under that parent id and for a search term both children match.
OTHER_TENANT_INVENTORY: tuple[SyncedItem, ...] = (
    _ad_unit("au_homepage", "Homepage of another tenant", "ACTIVE", created=-1, synced=-1, has_children=True),
    _ad_unit(
        "au_other_top",
        "Top of another tenant",
        "ACTIVE",
        created=-1,
        synced=-1,
        parent="au_homepage",
        path=["Homepage of another tenant", "Top of another tenant"],
    ),
    _item("label", "lb_other", "Label of another tenant", "STALE", -1, description="Another tenant's label"),
)

#: A placement of the target tenant under the GAM id its Homepage ad unit has: ``uq_gam_inventory``
#: includes the type, so two types may share an id. It is no part of the ad unit tree.
HOMEPAGE_ID_PLACEMENT = _item(
    "placement", "au_homepage", "Homepage Package", "ACTIVE", 1, description="Homepage ad units"
)

#: The root ad unit a later inventory sync of the target tenant brings in, created and synced
#: two days after ``LATEST_SYNC``.
RESYNCED_ROOT = _ad_unit("au_newsroom", "Newsroom", "ACTIVE", created=-2, synced=-2)


class SyncRun(NamedTuple):
    """One row of ``sync_jobs``: the columns ``SyncJobFactory`` is given for it."""

    sync_type: str
    status: str
    started_at: datetime
    completed_at: datetime | None
    error_message: str | None = None


#: What the target tenant's failed inventory sync recorded, which the sync status shows.
FAILED_SYNC_ERROR = "Inventory sync failed. Reference: bdd-inventory-sync"
#: The target tenant's sync jobs: the inventory sync that ran the latest sync completed, a
#: second one started two hours later and failed, and an orders sync started after both.
SYNC_JOBS: tuple[SyncRun, ...] = (
    SyncRun("inventory", "completed", LATEST_SYNC - timedelta(minutes=30), LATEST_SYNC),
    SyncRun(
        "inventory",
        "failed",
        LATEST_SYNC + timedelta(hours=2),
        LATEST_SYNC + timedelta(hours=2, minutes=5),
        FAILED_SYNC_ERROR,
    ),
    SyncRun("orders", "completed", LATEST_SYNC + timedelta(hours=5), LATEST_SYNC + timedelta(hours=5, minutes=1)),
)
#: Another tenant's inventory sync, started after every sync job of the target tenant.
OTHER_TENANT_SYNC_JOBS: tuple[SyncRun, ...] = (
    SyncRun("inventory", "completed", LATEST_SYNC + timedelta(hours=6), LATEST_SYNC + timedelta(hours=6, minutes=30)),
)

#: The inventory types the sync status reports on, each whether the tenant holds any or not.
_SYNC_STATUS_TYPES = ("ad_unit", "placement", "label", "custom_targeting_key", "audience_segment")
#: How many of the target tenant's ``SYNCED_INVENTORY`` items of each type are in each status.
_ONE_IN_EACH_STATUS = {"ACTIVE": 1, "INACTIVE": 1, "STALE": 1}
_STATUS_COUNTS: dict[str, dict[str, int]] = {
    "ad_unit": {"ACTIVE": 2, "INACTIVE": 1, "STALE": 1},
    "placement": _ONE_IN_EACH_STATUS,
    "label": _ONE_IN_EACH_STATUS,
    "custom_targeting_key": _ONE_IN_EACH_STATUS,
    "audience_segment": _ONE_IN_EACH_STATUS,
}


def expected_inventory_sync_check_body() -> dict[str, Any]:
    """Today's body of ``GET .../check-inventory-sync`` over ``SYNCED_INVENTORY``.

    Every item the tenant holds, of every type and status, and the latest time any of them was
    synced: ``LATEST_SYNC``, not the newest item's creation the day before.
    """
    return {"has_inventory": True, "inventory_count": 16, "last_sync": "2026-10-30T12:00:00+00:00"}


def expected_sync_status_body(tenant_id: str) -> dict[str, Any]:
    """Today's body of ``GET .../sync-status`` over ``SYNCED_INVENTORY`` and ``SYNC_JOBS``.

    Per type: how many items it holds, how many in each status, and when the type was last
    synced. Every type shows the tenant's newest inventory sync job, the failed one: not the
    orders sync that started after it, and not the other tenant's inventory sync.
    """
    newest_inventory_job = {
        "last_job_status": "failed",
        "last_job_time": "2026-10-30T14:00:00+00:00",
        "last_job_error": FAILED_SYNC_ERROR,
    }

    def of_type(total_count: int, status_counts: dict[str, int], last_synced: str) -> dict[str, Any]:
        """One type's entry: its counts and last sync, with the newest inventory sync job."""
        return {
            "total_count": total_count,
            "status_counts": status_counts,
            "last_synced": last_synced,
            **newest_inventory_job,
        }

    return {
        "tenant_id": tenant_id,
        "sync_status": {
            "ad_unit": of_type(4, _STATUS_COUNTS["ad_unit"], "2026-10-30T12:00:00+00:00"),
            "placement": of_type(3, _STATUS_COUNTS["placement"], "2026-10-29T12:00:00+00:00"),
            "label": of_type(3, _STATUS_COUNTS["label"], "2026-10-28T12:00:00+00:00"),
            "custom_targeting_key": of_type(3, _STATUS_COUNTS["custom_targeting_key"], "2026-10-27T12:00:00+00:00"),
            "audience_segment": of_type(3, _STATUS_COUNTS["audience_segment"], "2026-10-26T12:00:00+00:00"),
        },
    }


def expected_inventory_stats_body(tenant_id: str) -> dict[str, Any]:
    """Today's body of ``GET .../inventory-stats`` over ``SYNCED_INVENTORY``.

    Per type the tenant holds, how many of its items are in each status, STALE included: none of
    the other tenant's items, though one is a STALE label.
    """
    return {"tenant_id": tenant_id, "stats": _STATUS_COUNTS}


def expected_targeting_data_body() -> dict[str, Any]:
    """Today's body of ``GET .../targeting/all`` over ``SYNCED_INVENTORY``, each list in ``id`` order.

    Every custom targeting key, audience segment and label the tenant holds, in every status, and
    the tenant's latest sync. A label is active only in the ACTIVE status; an audience segment the
    sync stored no description for has none.
    """
    return {
        "customKeys": [
            {
                "id": "ck_campaign",
                "name": "campaign",
                "display_name": "Campaign",
                "status": "INACTIVE",
                "type": "FREEFORM",
            },
            {
                "id": "ck_legacy",
                "name": "legacy_key",
                "display_name": "Legacy key",
                "status": "STALE",
                "type": "FREEFORM",
            },
            {
                "id": "ck_section",
                "name": "section",
                "display_name": "Section",
                "status": "ACTIVE",
                "type": "PREDEFINED",
            },
        ],
        "audiences": [
            {
                "id": "as_auto_intenders",
                "name": "Auto Intenders",
                "description": None,
                "status": "INACTIVE",
                "size": 50000,
                "type": "THIRD_PARTY",
            },
            {
                "id": "as_lapsed",
                "name": "Lapsed Visitors",
                "description": None,
                "status": "STALE",
                "size": 3000,
                "type": "FIRST_PARTY",
            },
            {
                "id": "as_sports_fans",
                "name": "Sports Fans",
                "description": None,
                "status": "ACTIVE",
                "size": 120000,
                "type": "FIRST_PARTY",
            },
        ],
        "labels": [
            {"id": "lb_family", "name": "Family Safe", "description": "Safe for a family audience", "is_active": True},
            {"id": "lb_legacy", "name": "Legacy", "description": "Removed from GAM", "is_active": False},
            {"id": "lb_political", "name": "Political", "description": "Political advertising", "is_active": False},
        ],
        "last_sync": "2026-10-30T12:00:00+00:00",
    }


def in_id_order(targeting_body: dict[str, Any]) -> dict[str, Any]:
    """*targeting_body* of ``GET .../targeting/all`` with its three lists in ``id`` order, and nothing else changed.

    The route selects each list with no ORDER BY, so the order PostgreSQL returns the rows in is
    no part of what it answers.
    """
    lists = ("customKeys", "audiences", "labels")
    return {**targeting_body, **{key: sorted(targeting_body[key], key=lambda entry: entry["id"]) for key in lists}}


def _tree_unit(
    inventory_id: str,
    name: str,
    *,
    has_children: bool = False,
    parent: str | None = None,
    path: list[str] | None = None,
    matched_search: bool = False,
    children: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """An ACTIVE ad unit of ``_ad_unit``'s one size, as the inventory tree lists it; a root unless *parent* is given."""
    return {
        "id": inventory_id,
        "name": name,
        "status": "ACTIVE",
        "code": inventory_id.removeprefix("au_"),
        "path": path or [name],
        "parent_id": parent,
        "has_children": has_children,
        "matched_search": matched_search,
        "sizes": [{"width": 728, "height": 90}],
        "children": list(children),
    }


def _homepage_top(*, matched_search: bool = False) -> dict[str, Any]:
    """Top Banner, the target tenant's one ACTIVE ad unit under Homepage, as the inventory tree lists it."""
    return _tree_unit(
        "au_homepage_top",
        "Top Banner",
        parent="au_homepage",
        path=["Homepage", "Top Banner"],
        matched_search=matched_search,
    )


def expected_inventory_tree_body() -> dict[str, Any]:
    """Today's body of ``GET .../inventory/tree``, with no search and no parent, over ``SYNCED_INVENTORY``.

    The roots are the ACTIVE ad units with no parent: Homepage alone, whose ACTIVE child is no
    root and whose INACTIVE and STALE siblings are not ACTIVE. The counts are of ACTIVE items: two
    ad units, and one of each other type. ``last_sync`` is the tenant's latest sync.
    """
    return {
        "root_units": [_tree_unit("au_homepage", "Homepage", has_children=True)],
        "total_units": 1,
        "total_active_count": 2,
        "truncated": False,
        "root_count": 1,
        "search_active": False,
        "matching_count": 0,
        "placements": 1,
        "labels": 1,
        "custom_targeting_keys": 1,
        "audience_segments": 1,
        "last_sync": "2026-10-30T12:00:00+00:00",
    }


def expected_inventory_tree_children_body() -> dict[str, Any]:
    """Today's body of ``GET .../inventory/tree?parent_id=au_homepage`` over ``SYNCED_INVENTORY``.

    The ACTIVE ad units directly under the target tenant's Homepage: Top Banner alone. The
    other tenant's Homepage has the same GAM id, and its child is none of the target tenant's.
    """
    return {"units": [_homepage_top()], "truncated": False}


def expected_inventory_tree_search_body() -> dict[str, Any]:
    """Today's body of ``GET .../inventory/tree?search=top`` over ``SYNCED_INVENTORY``.

    Top Banner is the one ACTIVE ad unit of the target tenant whose name or path contains
    the term. Homepage, the unit above it, does not match: it is listed as the ancestor the match nests under,
    read by the GAM id the match names as its parent. The other tenant holds an ad unit under
    that id and a child that matches the term, and neither is counted or listed.
    """
    homepage = _tree_unit("au_homepage", "Homepage", has_children=True, children=[_homepage_top(matched_search=True)])
    return {
        "root_units": [homepage],
        "total_units": 2,
        "truncated": False,
        "search_active": True,
        "matching_count": 1,
    }


def _listed(inventory_ids: Sequence[str]) -> list[dict[str, Any]]:
    """The target tenant's items under *inventory_ids*, in that order, each as the inventory list answers an item."""
    held = {item.inventory_id: item for item in SYNCED_INVENTORY}
    return [
        {
            "id": item.inventory_id,
            "name": item.name,
            "type": item.inventory_type,
            "path": item.path,
            "status": item.status,
            "metadata": item.inventory_metadata,
        }
        for item in (held[inventory_id] for inventory_id in inventory_ids)
    ]


def expected_inventory_list_body(inventory_ids: Sequence[str]) -> dict[str, Any]:
    """Today's body of ``GET .../inventory-list`` when the items that match are *inventory_ids*, in that order.

    The scenario names the items and their order; the list is far under its limit, so it was not cut.
    """
    items = _listed(inventory_ids)
    return {"items": items, "count": len(items), "has_more": False}


def expected_inventory_list_by_ids_body(inventory_ids: Sequence[str]) -> dict[str, Any]:
    """Today's body of ``GET .../inventory-list?ids=...`` when the target tenant holds *inventory_ids* of them."""
    items = _listed(inventory_ids)
    return {"items": items, "total": len(items)}


def expected_resynced_inventory_tree_body() -> dict[str, Any]:
    """Today's body of the same request once the tenant holds ``RESYNCED_ROOT`` too.

    Newsroom is a second root, after Homepage by name, and a third ACTIVE ad unit, and the day
    it was synced is the tenant's latest sync.
    """
    body = expected_inventory_tree_body()
    return {
        **body,
        "root_units": [*body["root_units"], _tree_unit("au_newsroom", "Newsroom", has_children=False)],
        "total_units": 2,
        "total_active_count": 3,
        "root_count": 2,
        "last_sync": "2026-11-01T12:00:00+00:00",
    }


def expected_unsynced_body(route_name: str, tenant_id: str) -> dict[str, Any]:
    """Today's body of the inventory view *route_name* for a tenant that holds no synced inventory and ran no sync."""
    never_synced = {
        "total_count": 0,
        "status_counts": {},
        "last_synced": None,
        "last_job_status": None,
        "last_job_time": None,
        "last_job_error": None,
    }
    bodies: dict[str, dict[str, Any]] = {
        "inventory sync check": {"has_inventory": False, "inventory_count": 0, "last_sync": None},
        "sync status API": {"tenant_id": tenant_id, "sync_status": dict.fromkeys(_SYNC_STATUS_TYPES, never_synced)},
        "targeting data API": {"customKeys": [], "audiences": [], "labels": [], "last_sync": None},
        "inventory stats API": {"tenant_id": tenant_id, "stats": {}},
        "inventory tree API": {
            "root_units": [],
            "total_units": 0,
            "total_active_count": 0,
            "truncated": False,
            "root_count": 0,
            "search_active": False,
            "matching_count": 0,
            "placements": 0,
            "labels": 0,
            "custom_targeting_keys": 0,
            "audience_segments": 0,
            "last_sync": None,
        },
    }
    return bodies[route_name]


class AdminTenantScopingEnv(AdminAccountEnv):
    """Test environment for the tenant-scoping scenarios of #2203 and #2204.

    Same two transports as ``AdminAccountEnv``; adds the target tenant, the three caller
    memberships (elsewhere / inactive here / active here, in the role the scenario names),
    a super admin of another tenant, the target tenant's synced inventory, and the routes in
    ``ROUTES``.
    """

    def __init__(self, *, mode: str = "integration", base_url: str | None = None) -> None:
        super().__init__(mode=mode, base_url=base_url)
        self._target: TargetTenant | None = None
        self._form_row_ids: dict[str, str] = {}
        self._form_subdomain: str | None = None
        self._state_before_request: TenantState | None = None
        self._cleanups = ExitStack()

    def _setup(self) -> None:
        """No ambient super-admin grant for the member identity, on the app in this process."""
        super()._setup()
        self._cleanups.enter_context(no_configured_super_admins())

    def _cleanup(self) -> None:
        """Delete the tenants this env named through ``_new_tenant_id``, with their rows, and restore the settings.

        The e2e stack's database outlives the scenario: ``_reset_e2e_db`` in
        tests/bdd/conftest.py empties it before the next e2e scenario, and no fixture
        empties it after the last one.
        """
        with self._cleanups:
            super()._cleanup()

    def _new_tenant_id(self, prefix: str) -> str:
        """A unique tenant id whose deletion is registered before the tenant exists."""
        tenant_id = mint_id(prefix)
        self._cleanups.callback(delete_tenant, tenant_id)
        return tenant_id

    # ── Target tenant ─────────────────────────────────────────────────────

    @property
    def target(self) -> TargetTenant:
        assert self._target is not None, "seed_target_tenant() has not run"
        return self._target

    def seed_target_tenant(self) -> TargetTenant:
        """A tenant with one catalogue product, one active media buy and an active member who is not the caller."""
        with bound_factory_session():
            # Saved no policy: the policy scenarios start from NULL, and the page says so.
            tenant = TenantFactory(tenant_id=self._new_tenant_id("scope"), advertising_policy=None)
            product = ProductFactory(tenant=tenant, product_id=mint_id("prod"))
            buy = MediaBuyFactory(
                tenant=tenant,
                media_buy_id=mint_id("mb"),
                status="active",
                budget=ACTIVE_BUY_BUDGET,
                # Only the principal id is set: PrincipalFactory derives token_hash/token_prefix
                # from it (tests/factories/principal.py), so a unique id is a unique credential.
                principal__principal_id=mint_id("principal"),
            )
            _seed_member(tenant, OTHER_MEMBER_EMAIL, role=NON_MATCHING_ROW_ROLE)
            products_payload = [
                {
                    "product_id": product.product_id,
                    "name": product.name,
                    "description": product.description,
                    "delivery_type": product.delivery_type,
                }
            ]
            (package,) = buy.raw_request["packages"]
            assert package["product_id"] != product.product_id, "the buy must name a product id the tenant lacks"
            self._target = TargetTenant(
                tenant.tenant_id,
                buy.principal.principal_id,
                buy.principal.name,
                products_payload,
                buy.media_buy_id,
                package["product_id"],
            )
        return self._target

    def seed_target_product(self, product_id: str) -> None:
        """A product of the target tenant under *product_id*, such as the id of a default product."""
        self.seed_product(product_id, tenant_id=self.target.tenant_id)

    def seed_product_of_other_tenant(self, name: str) -> None:
        """Another tenant's product named *name*, under the product id the target tenant's media buy names."""
        with bound_factory_session():
            other = TenantFactory(tenant_id=self._new_tenant_id("other"))
            ProductFactory(tenant=other, product_id=self.target.media_buy_product_id, name=name)

    def seed_synced_inventory(self) -> None:
        """``SYNCED_INVENTORY`` and ``SYNC_JOBS`` in the target tenant; another tenant's later items and sync job."""
        with self._seeding(self.target.tenant_id) as (_, target):
            other = TenantFactory(tenant_id=self._new_tenant_id("other"))
            for factory, target_rows, other_rows in (
                (GAMInventoryFactory, SYNCED_INVENTORY, OTHER_TENANT_INVENTORY),
                (SyncJobFactory, SYNC_JOBS, OTHER_TENANT_SYNC_JOBS),
            ):
                for tenant, rows in ((target, target_rows), (other, other_rows)):
                    for row in rows:
                        factory(tenant=tenant, **row._asdict())

    def seed_placement_under_homepage_id(self) -> None:
        """``HOMEPAGE_ID_PLACEMENT`` in the target tenant: another type under the GAM id of its Homepage ad unit."""
        with self._seeding(self.target.tenant_id) as (_, target):
            GAMInventoryFactory(tenant=target, **HOMEPAGE_ID_PLACEMENT._asdict())

    def seed_completed_resync(self) -> None:
        """An inventory sync of the target tenant that completed just now, having brought in ``RESYNCED_ROOT``.

        A later inventory sync is still running. It is the tenant's most recently started
        job and has written nothing yet, so the sync a cached tree is checked against is the
        completed one before it.
        """
        with self._seeding(self.target.tenant_id) as (_, target):
            GAMInventoryFactory(tenant=target, **RESYNCED_ROOT._asdict())
            now = datetime.now(UTC)
            SyncJobFactory(tenant=target, **SyncRun("inventory", "completed", now, now)._asdict())
            SyncJobFactory(tenant=target, **SyncRun("inventory", "running", now + timedelta(seconds=1), None)._asdict())

    def seed_form_rows(self) -> None:
        """An account, a creative agent and a signals agent in the target tenant: the rows its edit forms open."""
        with bound_factory_session() as session:
            tenant = session.get(Tenant, self.target.tenant_id)
            self._form_row_ids = {
                "account_id": AccountFactory(tenant=tenant, account_id=mint_id("acc")).account_id,
                "creative_agent_id": str(CreativeAgentFactory(tenant=tenant).id),
                "signals_agent_id": str(SignalsAgentFactory(tenant=tenant).id),
            }

    def assign_creative_to_media_buy(self) -> None:
        """A creative assigned to the target tenant's media buy, so the creative review page links that campaign."""
        with bound_factory_session() as session:
            buy = session.get(MediaBuy, self.target.media_buy_id)
            assert buy is not None
            creative = CreativeFactory(tenant=buy.tenant, principal=buy.principal, creative_id=mint_id("creative"))
            CreativeAssignmentFactory(creative=creative, media_buy=buy)

    def put_target_on_gam(self, *, named_by: str) -> None:
        """Make the target a Google Ad Manager tenant, named by its ``ad server`` column or its ``adapter config`` alone.

        ``Tenant.is_gam_tenant`` reads both. Under ``adapter config`` the column keeps the
        factory's ``mock``, so only a reader of that property finds the tenant on GAM.
        """
        with bound_factory_session() as session:
            tenant = session.get(Tenant, self.target.tenant_id)
            if named_by == "ad server":
                tenant.ad_server = "google_ad_manager"
                session.commit()
            else:
                assert named_by == "adapter config", named_by
                AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager")

    def target_state(self) -> TenantState:
        """The target tenant's state now, read from the database."""
        with get_db_session() as session:
            tenant_id = self.target.tenant_id
            return TenantState(tenant_row_counts(session, tenant_id), tenant_rows(session, tenant_id, FORM_MODELS))

    @property
    def state_before_request(self) -> TenantState:
        """The target tenant's state as ``send()`` found it; compare ``target_state()`` against it after a rejection."""
        assert self._state_before_request is not None, "send() has not run"
        return self._state_before_request

    # ── Caller memberships ────────────────────────────────────────────────

    def login_as_member_of_other_tenant(self) -> None:
        """Active ``User`` row in a fresh home tenant, no row in the target."""
        self._sign_in_member(self._new_home_tenant(with_member=True))

    def login_with_target_membership(self, *, is_active: bool, role: UserRole = MEMBER_ROLE) -> None:
        """A ``User`` row in the TARGET tenant with ``is_active`` and *role* as given; session held via a fresh home tenant."""
        home_tenant_id = self._new_home_tenant(with_member=False)
        with self._seeding(self.target.tenant_id) as (_, target):
            _seed_member(target, MEMBER_EMAIL, is_active=is_active, role=role)
        self._sign_in_member(home_tenant_id)

    def login_as_super_admin_of_other_tenant(self) -> None:
        """A super admin signed in at a fresh home tenant, with no row in the target (#2204, AC4 as amended).

        The session is the one super-admin payload (``admin_session_payload``): it carries the
        keys ``is_super_admin()`` caches after a configured super admin's first check, so the
        grant reads the same on both transports without touching the stack's
        ``SUPER_ADMIN_EMAILS``. It is the deployment's own (Google) sign-in, as every member
        session here is: a session from a tenant's SSO is bound to that tenant and is never a
        super admin (``session_is_tenant_scoped``).
        """
        home_tenant_id = self._new_home_tenant(with_member=True)
        self.client.state_session(admin_session_payload(home_tenant_id, email=MEMBER_EMAIL))

    def state_test_credential_session(self, *, signed_in_elsewhere: bool = False) -> None:
        """A session carrying the keys the removed test-credential login wrote, naming a super admin of the target.

        Alone, or with *signed_in_elsewhere* beside a member's sign-in at a fresh home tenant
        that holds no row in the target. No production route writes these keys (#2293).
        """
        test_keys = {
            "test_user": MEMBER_EMAIL,
            "test_user_role": "super_admin",
            "test_user_name": "Test User",
            "test_tenant_id": self.target.tenant_id,
        }
        if signed_in_elsewhere:
            self._sign_in_member(self._new_home_tenant(with_member=True), extra=test_keys)
        else:
            self.client.state_session(test_keys)

    def _new_home_tenant(self, *, with_member: bool) -> str:
        """A tenant the session is logged in against. Never the target, so the bypass cannot fire."""
        with bound_factory_session():
            home = TenantFactory(tenant_id=self._new_tenant_id("home"))
            if with_member:
                _seed_member(home, MEMBER_EMAIL, role=NON_MATCHING_ROW_ROLE)
            return home.tenant_id

    def _sign_in_member(self, login_tenant_id: str, *, extra: Mapping[str, str] | None = None) -> None:
        """State a tenant user's session for ``MEMBER_EMAIL`` against ``login_tenant_id`` (never the target).

        *extra* is session keys stated beside the sign-in's own.
        """
        payload = member_session_payload(MEMBER_EMAIL, login_tenant_id, auth_method=None)
        self.client.state_session({**payload, **(extra or {})})

    # ── Requests ──────────────────────────────────────────────────────────

    def send(
        self, method: str, route_name: str, *, asks_for_json: bool = False, query: str | None = None
    ) -> AdminResponse:
        """One request to *route_name* of the target tenant; *query* is its query string, as the scenario writes it.

        API callers send ``Accept: application/json``. *asks_for_json* sends that header
        on a page route too, so a refusal states its reason instead of rendering the 403 page.
        """
        route = ROUTES[route_name]
        assert method in route.methods, f"{route_name} does not serve {method}"
        path = self.path_of(route_name)
        if query:
            path = f"{path}?{query}"
        # Read here, not at seeding: a Given after the Background adds the caller's own row.
        self._state_before_request = self.target_state()
        return self.client.request(
            method,
            path,
            data=dict(route.form or {}) if method == "POST" else None,
            headers={"Accept": "application/json"} if asks_for_json or path.startswith("/api/") else None,
        )

    def send_head_with_create_tenant_form(self) -> AdminResponse:
        """A HEAD request to the create tenant page that carries the form, filled in as a POST would send it.

        The form names a subdomain no other scenario names, so ``create_tenant_form_stored_a_tenant``
        reads whether this request created a tenant.
        """
        self._form_subdomain = mint_id("headform")
        self._cleanups.callback(self._delete_create_tenant_form_tenant)
        form = {
            "name": "Tenant from a HEAD request",
            "subdomain": self._form_subdomain,
            "virtual_host": f"{self._form_subdomain}.example.com",
        }
        return self.client.request("HEAD", self.CREATE_TENANT_PAGE, data=form)

    def create_tenant_form_stored_a_tenant(self) -> bool:
        """Whether a tenant holding the subdomain the create tenant form sent is now in the database."""
        return self._create_tenant_form_tenant_id() is not None

    def _create_tenant_form_tenant_id(self) -> str | None:
        """The id of the tenant that holds the subdomain the form sent, whatever id the handler gave it."""
        assert self._form_subdomain is not None, "send_head_with_create_tenant_form() has not run"
        with get_db_session() as session:
            tenant = TenantLookupRepository(session).find_by_subdomain(self._form_subdomain)
            return tenant.tenant_id if tenant is not None else None

    def _delete_create_tenant_form_tenant(self) -> None:
        if (tenant_id := self._create_tenant_form_tenant_id()) is not None:
            delete_tenant(tenant_id)

    def path_of(self, route_name: str) -> str:
        """The named route's path for the target tenant, its principal and the rows ``seed_form_rows`` added."""
        return ROUTES[route_name].path.format(
            tenant_id=self.target.tenant_id,
            principal_id=self.target.principal_id,
            media_buy_id=self.target.media_buy_id,
            advertiser_id=GAM_ADVERTISER_ID,
            **self._form_row_ids,
        )

    def load_page(self, route_name: str) -> AdminResponse:
        """The named page of the target tenant as the current caller loads it now, as a browser does."""
        return self.client.request("GET", self.path_of(route_name))
