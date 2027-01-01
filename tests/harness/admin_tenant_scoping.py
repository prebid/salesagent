"""Admin tenant-scoping harness for the routes of prebid/salesagent#2203 and #2204.

Drives ``GET /api/tenant/<tenant_id>/revenue-chart``, ``GET /api/tenant/<tenant_id>/products``,
``GET /api/tenant/<tenant_id>/products/suggestions``, ``GET,POST /tenant/<tenant_id>/policy/rules``
and ``POST /auth/oidc/test/<tenant_id>`` (#2203), the six GAM reporting routes of
``src/admin/blueprints/gam_reporting_api.py`` (#2204), ``GET /tenant/<tenant_id>/media-buys``,
which names products from the tenant's own catalogue, the Policy page with the admin-only
``POST /tenant/<tenant_id>/policy/update`` that saves it (#2692), and, for #2293, the tenant's form
pages over ``HEAD``, the deployment's create tenant page, the two pages that render the
dashboard with the GAM reporting page their Reports link opens, and the creative review page
with the media buy page its campaign links open, on the two admin transports ``AdminAccountEnv``
already provides — Flask ``test_client`` (integration) and ``requests.Session`` against the
Docker stack (e2e) — and seeds the tenants, memberships, catalogue and media buys the
scenarios grade.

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

from collections.abc import Mapping
from contextlib import ExitStack
from decimal import Decimal
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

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
    MediaBuyFactory,
    ProductFactory,
    SignalsAgentFactory,
    TenantFactory,
    UserFactory,
)
from tests.factories.mint import mint_id
from tests.harness.admin_accounts import AdminAccountEnv
from tests.harness.admin_client import AdminResponse
from tests.harness.admin_inventory_profile import rendered_form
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

#: The Creative Review section as an operator saves it. Every value differs from the default
#: the page offers a tenant that saved nothing, the reject threshold is not the slider's
#: minimum, and the category field carries stray spaces and an empty entry.
#: ``learn_from_overrides`` is absent, which is how a browser posts an unticked box.
CREATIVE_REVIEW_FORM: dict[str, str] = {
    "auto_approve_threshold": "1.0",
    "auto_reject_threshold": "0.75",
    "always_require_human_for": " alcohol ,, gambling ",
}

#: The four fields of the tenant's AI review policy, by the name each is posted under.
AI_REVIEW_POLICY_FIELDS = (
    "auto_approve_threshold",
    "auto_reject_threshold",
    "always_require_human_for",
    "learn_from_overrides",
)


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
    # The settings page and the save of its Business Rules form, which holds the Creative Review section.
    "settings page": TenantScopedRoute(f"{_TENANT}/settings", ("GET",)),
    "business rules route": TenantScopedRoute(f"{_TENANT}/settings/business-rules", ("POST",), CREATIVE_REVIEW_FORM),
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


class CreativeReviewSection(NamedTuple):
    """What the settings page shows for the tenant's AI review policy."""

    #: What the section's four policy fields submit as rendered: a checkbox only when ticked.
    fields: dict[str, list[str]]
    #: The text beside each slider.
    approve_label: str
    reject_label: str
    #: (min, max) of the form's range inputs, in document order.
    slider_ranges: list[tuple[str | None, str | None]]


def creative_review_section(page: AdminResponse) -> CreativeReviewSection:
    """The Creative Review section of the settings page *page*, as it rendered."""
    submitted = rendered_form(page, form_id="business-rules-form")
    soup = BeautifulSoup(page.data, "html.parser")
    form = soup.find("form", id="business-rules-form")
    labels = [soup.find(id=label_id) for label_id in ("approve_threshold_value", "reject_threshold_value")]
    assert form is not None and None not in labels, "the settings page has no Creative Review sliders"
    approve_label, reject_label = (label.get_text(strip=True) for label in labels)
    return CreativeReviewSection(
        fields={name: submitted[name] for name in AI_REVIEW_POLICY_FIELDS if name in submitted},
        approve_label=approve_label,
        reject_label=reject_label,
        slider_ranges=[(slider.get("min"), slider.get("max")) for slider in form.find_all("input", type="range")],
    )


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
    """A ``User`` row for *email* in *tenant*, holding *role*. Call it inside ``bound_factory_session()``."""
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


def expected_suggestions_body() -> dict[str, Any]:
    """Today's body of ``GET .../products/suggestions`` with no query parameters.

    Holds for a tenant whose catalogue shares no id with the default products (the seeded
    product id is unique), so every suggestion is new, industry-neutral and unboosted.
    """
    by_id = {product["product_id"]: product for product in get_default_products()}
    assert set(by_id) == set(_DEFAULT_SUGGESTION_ORDER), sorted(by_id)
    suggestions = [
        {**by_id[product_id], "already_exists": False, "is_industry_specific": False, "match_score": 100}
        for product_id in _DEFAULT_SUGGESTION_ORDER
    ]
    return {
        "suggestions": suggestions,
        "total_count": len(suggestions),
        "criteria": {"industry": None, "delivery_type": None, "max_cpm": None, "formats": []},
    }


class AdminTenantScopingEnv(AdminAccountEnv):
    """Test environment for the tenant-scoping scenarios of #2203 and #2204.

    Same two transports as ``AdminAccountEnv``; adds the target tenant, the three caller
    memberships (elsewhere / inactive here / active here, in the role the scenario names),
    a super admin of another tenant, and the routes in ``ROUTES``.
    """

    def __init__(self, *, mode: str = "integration", base_url: str | None = None) -> None:
        super().__init__(mode=mode, base_url=base_url)
        self._target: TargetTenant | None = None
        self._form_row_ids: dict[str, str] = {}
        self._form_subdomain: str | None = None
        self._tagged_creative_id: str | None = None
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

    def seed_product_of_other_tenant(self, name: str) -> None:
        """Another tenant's product named *name*, under the product id the target tenant's media buy names."""
        with bound_factory_session():
            other = TenantFactory(tenant_id=self._new_tenant_id("other"))
            ProductFactory(tenant=other, product_id=self.target.media_buy_product_id, name=name)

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

    # ── The AI review of one creative (prebid/salesagent#2603) ────────────

    def target_reviews_creatives_with_ai(self, *, decision: str, confidence: str) -> None:
        """The target tenant can run an AI review, and its model answers *decision* with *confidence*.

        What a review needs to run (``_ai_review_creative_impl``): review criteria, and a model of
        the tenant's own. The key is a fresh one the scripted model answers.
        """
        api_key = self.script_ai_review(decision=decision, confidence=confidence)
        with bound_factory_session() as session:
            tenant = session.get(Tenant, self.target.tenant_id)
            assert tenant is not None
            tenant.creative_review_criteria = "Approve creatives that are safe for the brand."
            tenant.ai_config = {"provider": "gemini", "model": "gemini-2.0-flash", "api_key": api_key}
            session.commit()

    def seed_tagged_creative(self, tag: str) -> None:
        """A creative of the target tenant whose stored row carries the tag *tag*.

        The AI reviewer's category rule reads the tags on the creative's stored row. No request
        can put them there (``sync_creatives`` does not store a buyer's tags), so the row is
        seeded with them.
        """
        with bound_factory_session() as session:
            buy = session.get(MediaBuy, self.target.media_buy_id)
            assert buy is not None
            creative = CreativeFactory(tenant=buy.tenant, principal=buy.principal, creative_id=mint_id("creative"))
            creative.data = {**creative.data, "tags": [tag]}
            session.commit()
            self._tagged_creative_id = creative.creative_id

    def save_creative_review_categories(self, categories: str) -> AdminResponse:
        """POST the Creative Review section as a tenant that saved nothing sees it, with *categories* typed in."""
        form = {
            "auto_approve_threshold": "0.9",
            "auto_reject_threshold": "0.9",
            "always_require_human_for": categories,
            "learn_from_overrides": "on",
        }
        return self.client.request("POST", self.path_of("business rules route"), data=form)

    def ask_for_ai_review_of_tagged_creative(self) -> AdminResponse:
        """The creative review page's AI review of the creative ``seed_tagged_creative`` added."""
        assert self._tagged_creative_id is not None, "seed_tagged_creative() has not run"
        return self.fetch_tenant_route(self.target.tenant_id, f"creatives/review/{self._tagged_creative_id}/ai-review")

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
        with bound_factory_session() as session:
            target = session.get(Tenant, self.target.tenant_id)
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

    def send(self, method: str, route_name: str, *, asks_for_json: bool = False) -> AdminResponse:
        """One request to *route_name* of the target tenant.

        API callers send ``Accept: application/json``. *asks_for_json* sends that header
        on a page route too, so a refusal states its reason instead of rendering the 403 page.
        """
        route = ROUTES[route_name]
        assert method in route.methods, f"{route_name} does not serve {method}"
        path = self.path_of(route_name)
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
