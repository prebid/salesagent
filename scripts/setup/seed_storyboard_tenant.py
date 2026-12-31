"""Seed the storyboard conformance tenant, from the pinned bundle's own test kit.

Run by the ``storyboard`` tox env's ``commands_pre``, from the TESTS container, with
``DATABASE_URL`` pointed at the stack's database. Deliberately not part of
``init_database_ci``: that script runs inside the server image too, where the bundle is
absent, and this needs the bundle. Splitting them is what lets this refuse rather than
degrade.

WHY THIS TENANT EXISTS AT ALL. The agent card publishes a tenant's STORED host
(``canonical_agent_url``), and the e2e stack runs two agent fronts against one database. A2A
is card-first: the runner fetches the card and follows the URL it names, so a tenant whose
host names nothing on the compose network errors every check with ``getaddrinfo ENOTFOUND``
while MCP is unaffected, because it reads no card. One tenant per front keeps each card true
about the agent that served it, and ``virtual_host`` is unique, so the two cannot collide.

Read inventory from the same release kit the runner grades. Both use
``storyboard_spec.pinned_version`` and the published bundle resolved by
``adcp_home``. The Python SDK can target a different patch release.

SCOPE: THIS TENANT ONLY. Nothing here touches the CI tenant, the isolation tenant or the
demo tenant. The kit describes one buyer against one seller, and its inventory is seeded
for the tenant the storyboard addresses and no other — a seller that carried
``acme-outdoor``'s properties everywhere would make every other suite's inventory
assertions depend on a conformance fixture.
"""

import sys
import uuid
from decimal import Decimal
from pathlib import Path

# Add the project root directory to Python path to ensure imports work
project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

#: The subdomain the storyboard tenant answers on, and the value the runner puts in
#: ``x-adcp-tenant``. Owned HERE and imported by
#: ``tests/storyboard/test_storyboard_conformance.py``, because this script is what makes
#: it true in the database: the tenant_id is a fresh uuid4 per seed, so the subdomain is
#: the only stable spelling and a second literal is a silent 401 the day one of them moves.
STORYBOARD_SUBDOMAIN = "storyboard"

#: The host the storyboard agent is ACTUALLY served on: ``adcp-server-storyboard``, behind
#: the shared tls-proxy whose ``map $ssl_server_name`` routes this SNI name to it
#: (config/nginx/nginx-tls-test.conf.template, docker-compose.e2e.yml). Covered by the
#: generated ``*.adcp.test`` wildcard certificate.
#: THE ORIGIN, PORT INCLUDED. This is the string the agent card publishes, and an A2A
#: client connects to what the card says: advertising ``https://storyboard.adcp.test/a2a``
#: for an agent listening on 8443 points every client at a closed port, which took the A2A
#: conformance axis from 27 passing checks to zero. The port comes off where a hostname is
#: wanted: ``Tenant.virtual_host_name``, which the tenant lookup reads
#: (``http_utils.hostname_of``).
STORYBOARD_VIRTUAL_HOST = "storyboard.adcp.test:8443"

#: The credential the runner presents. Distinct from the CI token because a principal
#: belongs to exactly one tenant: the resolver looks a token up INSIDE the detected tenant,
#: so this token is only valid inside this tenant. ``tox.ini``'s STORYBOARD_AUTH_TOKEN
#: default carries a literal copy, as its own comment says, because an ini file cannot
#: import a Python constant — the two must move together.
STORYBOARD_TOKEN = "storyboard-test-token"

#: The inventory kit named by storyboard ``prerequisites.test_kit``,
#: relative to the bundle's ``compliance/`` root.
STORYBOARD_TEST_KIT = "test-kits/acme-outdoor.yaml"

#: The kit ``universal/billing-gate-dispatch.yaml`` names: the coordination contract for
#: the per-buyer-agent billing gate. Its ``commercial_relationship`` is the onboarding state
#: the seller records for the calling agent before the storyboard runs.
BILLING_GATE_TEST_KIT = "test-kits/billing-gate-runner.yaml"


def grading_compliance_root() -> Path:
    """Resolve the test tenant's fixtures only when seeding, after bundle setup."""
    from scripts.audit import storyboard_spec

    version = storyboard_spec.pinned_version(project_root)
    return storyboard_spec.dist_root(storyboard_spec.adcp_home(project_root, version), version)


def _kit(name: str) -> dict:
    """The pinned test kit at ``compliance/<name>``. RAISES when the bundle does not resolve.

    A missing kit is a refusal, not a default: every fact read from one is a fact the
    runner grades, so seeding without it moves the failure into the run and makes it look
    like a conformance gap.
    """
    import yaml

    kit_path = grading_compliance_root() / name
    if not kit_path.is_file():
        raise FileNotFoundError(
            f"pinned test kit not found at {kit_path}. The storyboard tenant is READ from the bundle, "
            f"so there is nothing to seed without it — run .github/actions/_adcp-bundle."
        )
    return yaml.safe_load(kit_path.read_text(encoding="utf-8")) or {}


def kit_declares_sandbox() -> bool:
    """Whether ``acme-outdoor.yaml`` is a SANDBOX kit, and so whether this seller must accept
    sandbox provisioning (``Tenant.account_sandbox``).

    The storyboards that name the kit provision ``sandbox: true`` accounts through
    ``sync_accounts`` (``notification_config_*``), and the provisioning gate refuses a
    sandbox entry for a seller that has not declared ``account.sandbox``. The column
    defaults FALSE, so a tenant that does not say it answers UNSUPPORTED_FEATURE to every
    one of them.
    """
    return bool(_kit(STORYBOARD_TEST_KIT).get("sandbox"))


def kit_runner_is_passthrough_only() -> bool:
    """Whether the billing-gate kit declares the calling agent passthrough-only.

    The kit's own words: "the seller-under-test records the test caller's commercial state
    in its onboarding system before the storyboard runs". That record is
    ``Principal.billing_passthrough_only``, and the runner's principal is the caller.
    """
    return _kit(BILLING_GATE_TEST_KIT).get("commercial_relationship") == "passthrough_only"


def kit_property_domains() -> tuple[str, ...]:
    """The domains ``acme-outdoor.yaml`` says this seller's inventory must contain.

    From ``inventory_targets.matching_properties.expected_identifiers``.
    ``media_buy_seller/inventory_list_targeting`` resolves a PropertyListReference against
    the seller's own inventory and grades the match, so these have to be rows — but WHICH
    domains is the kit's decision.

    The kit's ``no_match_properties`` / ``no_match_collections`` siblings are deliberately
    NOT read: ``inventory_list_no_match`` grades that a list naming inventory this seller
    does not carry resolves to a truthful ZERO, so seeding those would break the scenario
    that needs them absent.

    RAISES when the bundle does not resolve (``_kit``). On this path that is a hard
    prerequisite, not a degradation: the suite's own ``_bundle_gate`` already FAILS rather
    than skips when the bundle is missing.
    """
    kit = _kit(STORYBOARD_TEST_KIT)
    identifiers = ((kit.get("inventory_targets") or {}).get("matching_properties") or {}).get(
        "expected_identifiers"
    ) or []
    domains = tuple(i["value"] for i in identifiers if i.get("type") == "domain" and i.get("value"))
    if not domains:
        raise ValueError(
            f"{STORYBOARD_TEST_KIT} declares no matching_properties domain identifiers; "
            f"inventory_list_targeting cannot match anything this seller carries."
        )
    return domains


def _kit_accounts() -> tuple[tuple[tuple[str, str, bool], ...], tuple[str, ...]]:
    """The (brand_domain, operator, sandbox) accounts the storyboards will ASK FOR.

    Read from the bundle, for the same reason the inventory is: a hand-written copy is
    wrong the day the pin moves, and wrong silently. This one was worse than that -- it was
    wrong on the day it was written (``acme-outdoor.example`` for a kit whose brand domain
    is ``acmeoutdoor.example``, and the brand domain again where the operator goes), and the
    symptom was 251 storyboard steps answering ACCOUNT_NOT_FOUND about products they never
    reached.

    THE DERIVATION. Every step's ``sample_request.account`` is the exact reference the
    runner will send. A reference is ours to seed when its brand domain is one a test kit
    DECLARES (``brand.house.domain``) -- that is what "this seller implements the kit"
    means. ``otherbrand.example`` belongs to no kit, so it is not seeded and stays
    ACCOUNT_NOT_FOUND, which is what the isolation steps that send it grade.

    SANDBOX IS PART OF THE KEY, not a flag. ``AccountReference.sandbox`` defaults to false
    and ``_scope_natural_key`` matches NULL-or-false for it, so a brand asked for both ways
    needs TWO accounts -- which is exactly why the bundle ships ``acme-outdoor.yaml``
    (sandbox) and ``acme-outdoor-live.yaml`` (live) under one brand domain.

    A bare ``{"sandbox": true}`` reference is skipped by construction: ``AccountReference``
    requires brand and operator, so such a payload is not an account reference at the pin
    and has no natural key to seed.
    """
    import yaml

    compliance = grading_compliance_root()
    if not compliance.is_dir():
        raise FileNotFoundError(
            f"pinned compliance bundle not found at {compliance}. The storyboard tenant's accounts are READ "
            f"from it, so there is nothing to seed without it — run .github/actions/_adcp-bundle."
        )

    kit_domains = set()
    for kit_path in sorted((compliance / "test-kits").glob("*.yaml")):
        kit = yaml.safe_load(kit_path.read_text(encoding="utf-8")) or {}
        domain = ((kit.get("brand") or {}).get("house") or {}).get("domain")
        if domain:
            kit_domains.add(domain)

    references: set[tuple[str, str, bool]] = set()
    literal: set[str] = set()
    created: set[str] = set()
    for path in sorted(path for group in ("domains", "universal") for path in (compliance / group).rglob("*.yaml")):
        try:
            board = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if not isinstance(board, dict) or "phases" not in board:
            continue
        for phase in board.get("phases") or []:
            for step in phase.get("steps") or []:
                request = step.get("sample_request") or {}
                account = request.get("account") or {}
                if not isinstance(account, dict):
                    continue
                key = account.get("account_id")
                if isinstance(key, str) and key and "$" not in key and "{" not in key:
                    if request.get("scenario") == "seed_account":
                        created.add(key)
                    elif account.get("sandbox") is True or (
                        "sandbox" not in account and (board.get("prerequisites") or {}).get("controller_seeding")
                    ):
                        literal.add(key)
                domain = (account.get("brand") or {}).get("domain")
                operator = account.get("operator")
                if domain in kit_domains and operator:
                    references.add((domain, operator, bool(account.get("sandbox"))))

    if not references:
        raise ValueError(
            "no storyboard step names an account whose brand a test kit declares; "
            "every account-bearing step would answer ACCOUNT_NOT_FOUND."
        )
    return tuple(sorted(references)), tuple(sorted(literal - created))


def kit_account_references() -> tuple[tuple[str, str, bool], ...]:
    """Natural account keys required by the runner."""
    return _kit_accounts()[0]


def kit_literal_account_ids() -> tuple[str, ...]:
    """Sandbox fixture IDs the runner references without creating."""
    return _kit_accounts()[1]


#: The live-mode principal ``universal/comply-controller-mode-gate.yaml`` authenticates as.
LIVE_MODE_TEST_KIT = "test-kits/acme-outdoor-live.yaml"


def kit_live_mode_principal() -> tuple[str, str]:
    """(api_key, brand domain) of the live-mode principal the controller's mode gate is graded with.

    The kit's api_key is a credential this seller must recognise as a principal holding only
    LIVE accounts, so that ``comply_test_controller`` refuses it with FORBIDDEN.
    """
    kit = _kit(LIVE_MODE_TEST_KIT)
    return str(kit["auth"]["api_key"]), str(kit["brand"]["house"]["domain"])


#: The account the runner targets on every ``comply_test_controller`` call that names none of
#: its own: ``@adcp/sdk``'s default ``{brand: {domain: "test.example"}, operator: "test.example"}``
#: with ``sandbox: true`` forced on (its request builder and ``test-controller`` helper). The
#: controller refuses any account the caller does not hold as a sandbox account, so the runner's
#: principal needs this one granted, and the live-mode principal must not have it.
RUNNER_CONTROLLER_ACCOUNT = ("test.example", "test.example", True)


def account_id_for(brand_domain: str, operator: str, sandbox: bool) -> str:
    """Give each kit operator a distinct, bounded ID, retaining the direct brand's handle."""
    if operator == brand_domain:
        return f"{brand_domain.replace('.', '-')}-{'sandbox' if sandbox else 'live'}"
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{brand_domain}/{operator}/{sandbox}"))


def seed_storyboard_tenant() -> str:
    """Create (or converge) the storyboard tenant and everything it needs. Returns its id.

    REFUSES on a production deployment, before it reads the bundle or opens a session: the
    principal it creates authenticates with :data:`STORYBOARD_TOKEN`, which is written in
    this repository.
    """
    from scripts.setup.production_guard import refuse_on_production

    refuse_on_production(
        "seed the storyboard tenant", "it would create a principal whose bearer token is published in this repository"
    )

    from datetime import UTC, datetime

    from adcp.types import BrandReference
    from adcp.types import DeliveryType as LibraryDeliveryType
    from adcp.types import PricingModel as LibraryPricingModel
    from sqlalchemy import select

    from scripts.setup.seed_advertising_policy import unchecked_advertising_policy
    from scripts.setup.seed_products import canonical_declaration, seed_product, seed_verified_website
    from src.core.credentials import hash_token
    from src.core.database.database_session import get_db_session
    from src.core.database.models import (
        Account,
        AdapterConfig,
        CurrencyLimit,
        Product,
        PropertyTag,
        Tenant,
    )
    from src.core.database.repositories.account import AccountRepository, NaturalKey
    from src.core.database.repositories.principal import PrincipalRepository
    from src.core.database.repositories.principal_lookup import find_principal_by_token_hash
    from src.services.tenant_provisioning import (
        CurrencyLimitSetup,
        ProductSpec,
        TenantSetup,
        build_adapter_config,
        build_currency_limits,
        build_tenant,
    )
    from tests.storyboard.bundle import materialize_bundle

    currency_limits = tuple(CurrencyLimitSetup(code, Decimal("500"), Decimal("50000")) for code in ("USD", "EUR"))

    # Resolved BEFORE any write: a missing bundle is a refusal, and refusing after seeding
    # a tenant would leave the database half-configured for the next run to inherit. This
    # runs ahead of the grading suite, so it puts the bundle on disk the same way the suite
    # does rather than requiring a separate download step first.
    if (failure := materialize_bundle()) is not None:
        raise FileNotFoundError(failure)
    domains = kit_property_domains()
    references, literal_ids = _kit_accounts()
    accounts = sorted({*references, RUNNER_CONTROLLER_ACCOUNT})
    account_sandbox = kit_declares_sandbox()
    passthrough_only = kit_runner_is_passthrough_only()

    print("=" * 60)
    print(f"Seeding storyboard conformance tenant ({STORYBOARD_SUBDOMAIN}) at {STORYBOARD_VIRTUAL_HOST}")
    print(f"Inventory from the pinned bundle's {STORYBOARD_TEST_KIT}: {len(domains)} properties")
    print(f"Accounts derived from the bundle's storyboards: {len(accounts)}")
    print(f"account.sandbox from {STORYBOARD_TEST_KIT}: {account_sandbox}")
    print(f"Runner passthrough-only: {passthrough_only}")
    print("=" * 60)

    with get_db_session() as session:
        stmt = select(Tenant).filter_by(subdomain=STORYBOARD_SUBDOMAIN)
        existing = session.scalars(stmt).first()

        if existing:
            tenant_id = existing.tenant_id
            # Re-assert the field this tenant exists FOR, so a row seeded before it was
            # added converges instead of silently keeping the old identity.
            if existing.virtual_host != STORYBOARD_VIRTUAL_HOST:
                existing.virtual_host = STORYBOARD_VIRTUAL_HOST
                session.flush()
                print(f"  ✓ Re-asserted virtual_host: {STORYBOARD_VIRTUAL_HOST}")
            existing.account_sandbox = account_sandbox
            # A tenant with no saved policy serves no products (#2698).
            if existing.advertising_policy is None:
                existing.advertising_policy = unchecked_advertising_policy()
            print(f"  ✓ Tenant already exists (ID: {tenant_id})")
        else:
            tenant_id = str(uuid.uuid4())
            now = datetime.now(UTC)
            setup = TenantSetup(
                tenant_id=tenant_id,
                name="Storyboard Conformance Tenant",
                subdomain=STORYBOARD_SUBDOMAIN,
                virtual_host=STORYBOARD_VIRTUAL_HOST,
                account_sandbox=account_sandbox,
                billing_plan="test",
                enable_axe_signals=False,
                is_active=True,
                authorized_emails=["storyboard@example.com"],
                authorized_domains=None,
                advertising_policy=unchecked_advertising_policy(),
                auto_approve_format_ids=["display_300x250_image", "display_728x90_image", "video_standard_30s"],
                human_review_required=False,
                auth_setup_mode=False,
                adapter="mock",
                principal_token=STORYBOARD_TOKEN,
                currency_limits=currency_limits,
            )
            session.add(build_tenant(setup, now=now))
            try:
                session.flush()
                session.add(build_adapter_config(setup, now=now))
                session.commit()
                print(f"  ✓ Created tenant (ID: {tenant_id})")
            except Exception as e:
                session.rollback()
                print(f"  ⚠️  Tenant race condition: {e}")
                existing = session.scalars(stmt).first()
                if not existing:
                    raise ValueError("Failed to create or find the storyboard tenant") from e
                tenant_id = existing.tenant_id

        adapter = session.scalars(select(AdapterConfig).filter_by(tenant_id=tenant_id)).one_or_none()
        if adapter is None:
            adapter = build_adapter_config(
                TenantSetup(
                    name="Storyboard Conformance Tenant",
                    virtual_host=STORYBOARD_VIRTUAL_HOST,
                    tenant_id=tenant_id,
                    adapter="mock",
                )
            )
            session.add(adapter)
        if adapter.adapter_type != "mock":
            raise ValueError("Storyboard tenant requires the mock adapter")
        config = adapter.config_json or {}
        # total_budget_redistribution exercises 40 million impressions in one package.
        adapter.config_json = {
            **config,
            "test_behavior": {**config.get("test_behavior", {}), "max_impressions": 100_000_000},
        }
        session.commit()

        # Its own principal: a token resolves only INSIDE its tenant.
        existing_principal = find_principal_by_token_hash(session, hash_token(STORYBOARD_TOKEN))
        if not existing_principal:
            principal_id = str(uuid.uuid4())
            PrincipalRepository(session, tenant_id).create_with_token(
                STORYBOARD_TOKEN,
                principal_id=principal_id,
                name="Storyboard Conformance Principal",
                platform_mappings={"mock": {"advertiser_id": "storyboard-advertiser"}},
                billing_passthrough_only=passthrough_only,
            )
            try:
                session.commit()
                print(f"  ✓ Created principal (ID: {principal_id})")
            except Exception as e:
                session.rollback()
                print(f"  ⚠️  Principal race condition: {e}")
                principal_id = find_principal_by_token_hash(session, hash_token(STORYBOARD_TOKEN)).principal_id
        else:
            principal_id = existing_principal.principal_id
            existing_principal.billing_passthrough_only = passthrough_only
            print(f"  ✓ Principal already exists (ID: {principal_id})")

        repo = AccountRepository(session, tenant_id)

        def grant(holder: str, account_id: str) -> None:
            if not repo.has_access(holder, account_id):
                repo.grant_access(holder, account_id)

        for literal_id in literal_ids:
            existing_account = session.scalars(
                select(Account).filter_by(tenant_id=tenant_id, account_id=literal_id)
            ).first()
            if existing_account is None:
                session.add(
                    Account(tenant_id=tenant_id, account_id=literal_id, name=literal_id, status="active", sandbox=True)
                )
                session.flush()
            elif not existing_account.sandbox:
                raise ValueError(f"Sandbox fixture {literal_id} collides with a live account")
            grant(principal_id, literal_id)

        # THE ACCOUNTS THE RUNNER WILL ASK FOR, and a grant for each. Resolution is
        # access-scoped, so an account row alone answers AUTHORIZATION_ERROR — the grant is
        # what makes it resolvable.
        account_ids = {}
        for brand_domain, operator, sandbox in accounts:
            # Reuse handles from previous runs even when the ID scheme has changed.
            key = NaturalKey.from_parts(brand_domain, None, operator, sandbox)
            account = repo.get_by_natural_key(key)
            account_id = account.account_id if account else account_id_for(brand_domain, operator, sandbox)
            account_ids[brand_domain, operator, sandbox] = account_id
            if account is None:
                session.add(
                    Account(
                        tenant_id=tenant_id,
                        account_id=account_id,
                        name=f"{brand_domain} via {operator}",
                        status="active",
                        operator=operator,
                        brand=BrandReference(domain=brand_domain),
                        sandbox=sandbox,
                    )
                )
                # Composite FKs with no ORM relationship: the unit of work has nothing to
                # order the INSERTs by, so the parent must be on the database first.
                session.flush()

            grant(principal_id, account_id)
        print(f"  ✓ {len(accounts)} account(s) + grants: {', '.join(account_ids.values())}")

        # The LIVE-MODE principal (comply-controller-mode-gate.yaml), granted only the live
        # accounts of its kit's brand: the controller must refuse it before any scenario runs.
        live_token, live_domain = kit_live_mode_principal()
        live_principal = find_principal_by_token_hash(session, hash_token(live_token))
        if live_principal is None:
            live_principal = PrincipalRepository(session, tenant_id).create_with_token(
                live_token,
                principal_id=str(uuid.uuid4()),
                name="Storyboard Live-Mode Principal",
                platform_mappings={"mock": {"advertiser_id": "storyboard-live-advertiser"}},
            )
            session.flush()
        for (brand_domain, _operator, sandbox), account_id in account_ids.items():
            if not sandbox and brand_domain == live_domain:
                grant(live_principal.principal_id, account_id)
        print(f"  ✓ Live-mode principal for the controller's mode gate ({LIVE_MODE_TEST_KIT})")

        now = datetime.now(UTC)
        # Budget validation refuses a currency with no limit row, and
        # media_buy_seller/pricing_currency_filter reads a multi-currency catalog.
        for currency_limit in build_currency_limits(tenant_id, currency_limits):
            if not session.scalars(
                select(CurrencyLimit).filter_by(tenant_id=tenant_id, currency_code=currency_limit.currency_code)
            ).first():
                session.add(currency_limit)

        if not session.scalars(select(PropertyTag).filter_by(tenant_id=tenant_id, tag_id="all_inventory")).first():
            session.add(
                PropertyTag(
                    tag_id="all_inventory",
                    tenant_id=tenant_id,
                    name="All Inventory",
                    description="Default tag for the storyboard tenant",
                    created_at=now,
                    updated_at=now,
                )
            )

        for domain in domains:
            seed_verified_website(session, tenant_id, domain)

        try:
            session.commit()
            print(f"  ✓ 2 currency limits, property tag, {len(domains)} authorized properties: {', '.join(domains)}")
        except Exception as e:
            session.rollback()
            print(f"  ⚠️  Prerequisites race condition: {e}")

        # A CATALOGUE, because the product-dependent storyboards cannot start without one:
        # get_products_brief is the FIRST step of error_compliance::nonexistent_product,
        # error_compliance::reversed_dates_error, governance_conditions::get_products_brief
        # and refine_products::get_products_brief, and everything downstream depends on it,
        # so an empty catalogue fails those four and leaves inventory_list_targeting
        # failing too.
        #
        # The test kit declares no products: per-storyboard catalogue state is what
        # comply_test_controller seeds (#1834), and half the 249 skipped checks wait on it.
        # These two are the generic catalogue a buy flow needs to get off the ground, the
        # same shape the CI tenant carries.
        products: list[ProductSpec] = [
            {
                "product_id": "storyboard_display_premium",
                "name": "Premium Display Advertising",
                "description": "High-impact display ads across premium content",
                "format_options": [
                    canonical_declaration("image", "display_300x250_image", width=300, height=250),
                    canonical_declaration("image", "display_728x90_image", width=728, height=90),
                ],
                "targeting_template": {"geo": ["US"], "device_type": "any"},
                "delivery_type": LibraryDeliveryType.guaranteed,
                "pricing": {"model": LibraryPricingModel.cpm, "rate": 15.0, "is_fixed": True},
            },
            {
                "product_id": "storyboard_video_premium",
                "name": "Premium Video Advertising",
                "description": "Pre-roll video ads with guaranteed completion rates",
                "format_options": [
                    canonical_declaration("video_hosted", "video_standard_30s", duration_ms_exact=30000),
                ],
                "targeting_template": {"geo": ["US"], "device_type": "any"},
                "delivery_type": LibraryDeliveryType.guaranteed,
                "pricing": {"model": LibraryPricingModel.cpm, "rate": 25.0, "is_fixed": True},
            },
        ]
        for p in products:
            if seed_product(session, tenant_id, p):
                print(f"  ✓ Created product: {p['name']}")
            else:
                print(f"  ℹ️  Product already exists: {p['name']}")

        session.commit()
        seeded = session.scalars(select(Product).filter_by(tenant_id=tenant_id)).all()
        # Loudly, because an empty catalogue is exactly the failure this block exists to
        # prevent and it shows up four storyboards later as a conformance gap.
        if not seeded:
            raise ValueError("storyboard tenant has no products; every get_products storyboard will fail")
        print(f"  ✓ Catalogue: {len(seeded)} products")

    print("✅ Storyboard tenant ready")
    return tenant_id


if __name__ == "__main__":
    from src.core.config import load_settings

    load_settings()
    try:
        seed_storyboard_tenant()
    except Exception as e:
        print(f"Error seeding the storyboard tenant: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
