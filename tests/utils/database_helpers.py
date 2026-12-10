"""Database helper utilities for tests.

Provides consistent patterns for creating test database objects with proper
timestamp handling and field validation to prevent common test issues.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from src.core.database.models import (
    AdServerConnection,
    AuditLog,
    Base,
    Context,
    Creative,
    CreativeAssignment,
    CurrencyLimit,
    MediaBuy,
    MediaPackage,
    ObjectWorkflowMapping,
    Principal,
    Product,
    PropertyTag,
    Publisher,
    PushNotificationConfig,
    SigningKey,
    Tenant,
    TenantAuthConfig,
    User,
    WebhookDeliveryLog,
    WorkflowStep,
)
from tests.factories.principal import plaintext_token_for

#: The suffix every fixture-minted host carries. ``.test`` is reserved by RFC 2606 precisely
#: so it can never resolve, and ``adcp.test`` is the convention
#: ``scripts/setup/seed_storyboard_tenant.py`` established and the wildcard test certificate
#: already covers. Deliberately NOT ``.example.com``: a fixture host is not a real origin and
#: must not read like one.
TEST_VHOST_SUFFIX = "adcp.test"


def vhost_for(tenant_id: str) -> str:
    """A fixture host for *tenant_id* — the one derivation, called rather than copied.

    ``tenants.virtual_host`` is NOT NULL and ``ix_tenants_virtual_host`` is UNIQUE, so every
    fixture tenant needs a host and no two may share one. Deriving it from the tenant_id
    satisfies both at once, and doing it HERE means the convention has one definition: this
    expression was inlined at two dozen call sites before it was extracted, which is the
    shape CLAUDE.md names a defect rather than a style preference.

    Underscores become hyphens because a tenant_id may hold them and a DNS label may not.
    Nothing routes to the result — a fixture addresses its tenant directly, by id — so this is
    a value that satisfies a column, not a claim about where anything is served.
    """
    return f"{tenant_id.replace('_', '-')}.{TEST_VHOST_SUFFIX}"


def add_connection(session, tenant_id: str, adapter_type: str = "mock", **columns: Any) -> AdServerConnection:
    """*tenant_id*'s ad-server connection, committed on *session*, for a tenant built by hand.

    Every production path that creates a tenant writes its connection, and every product names
    it (RFC #2529 §3), so a tenant a test builds outside ``TenantFactory`` gets one here. The
    factory commits *session*, the tenant with it, and the row carries the ``connection_id``
    the tenant's products then name.
    """
    from tests.factories import AdServerConnectionFactory

    with bind_factories_to_session(session):
        return AdServerConnectionFactory(tenant_id=tenant_id, adapter_type=adapter_type, **columns)


def add_product_prerequisites(
    session,
    tenant_id: str,
    *,
    min_package_budget: float = 100.0,
    max_daily_package_spend: float = 10000.0,
    tag_description: str = "All inventory",
) -> None:
    """The three rows a product cannot exist without, added to *session*.

    CLAUDE.md states the chain: ``Tenant -> CurrencyLimit (USD, required for budget
    validation) -> PropertyTag ("all_inventory", required for property_tags references)``,
    and a product requires BOTH. It also names the tenant's ad-server connection
    (:func:`add_connection`). Spelling it out per test file is one logical operation
    repeated, and pylint's R0801 ratchet caught it as such the moment two of those blocks
    became identical.

    The budget floors are parameters because callers genuinely differ on them — a test
    grading minimum-spend refusal needs a floor its request can fall under — and folding
    them to one value would change what those tests grade.

    Adds the currency and the tag without committing: the caller is mid-transaction with more
    rows to come. The connection is committed (:func:`add_connection`), the tenant with it.
    """
    add_connection(session, tenant_id)
    session.add(
        CurrencyLimit(
            tenant_id=tenant_id,
            currency_code="USD",
            min_package_budget=min_package_budget,
            max_daily_package_spend=max_daily_package_spend,
        )
    )
    session.add(
        PropertyTag(
            tenant_id=tenant_id,
            tag_id="all_inventory",
            name="All Inventory",
            description=tag_description,
        )
    )


def seed_tenant_with_principal(
    session,
    tenant_id: str = "default",
    *,
    principal_id: str = "test_principal",
    name: str = "Test Tenant",
    subdomain: str = "test-tenant",
) -> None:
    """One tenant and one principal that can authenticate against it, COMMITTED.

    The pair a raw-SQL smoke test needs before it can query anything: two scripts asked for
    exactly this, byte for byte, which is how R0801 found them.

    Commits, unlike the other seeders here, because its callers close the ORM session and
    then reconnect with psycopg2 — the rows have to be visible to a different connection.
    """
    session.add(create_tenant_with_timestamps(tenant_id=tenant_id, name=name, subdomain=subdomain))
    session.add(
        Principal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=tenant_id,
            principal_id=principal_id,
            name="Test Principal",
            platform_mappings={"mock": {"advertiser_id": "test-advertiser"}},
        )
    )
    session.commit()


def seed_tenant_with_product_prerequisites(
    session,
    tenant_id: str,
    *,
    name: str = "Test Tenant",
    subdomain: str | None = None,
    **tenant_kwargs: Any,
) -> Tenant:
    """A tenant AND :func:`add_product_prerequisites` for it, for the common case."""
    tenant = create_tenant_with_timestamps(
        tenant_id=tenant_id,
        name=name,
        subdomain=subdomain if subdomain is not None else tenant_id.replace("_", "-"),
        **tenant_kwargs,
    )
    session.add(tenant)
    add_product_prerequisites(session, tenant_id)
    return tenant


@contextmanager
def bind_factories_to_session(session):
    """Temporarily bind factory_boy factories to the given session.

    Lets callers use factories outside the IntegrationEnv harness without touching
    global state permanently: the previous binding is SAVED and RESTORED, not nulled.
    That distinction is the reason this is the shared discipline — a bind-then-None
    fixture is only correct when it is guaranteed outermost, and nothing guarantees
    that. Restoring is right whether or not something outside had already bound.

    Complementary to the harness's own check rather than in tension with it:
    IntegrationEnv asserts factories are UNBOUND on entry, which catches a leak;
    this restores on exit, which prevents one.
    """
    from tests.factories import ALL_FACTORIES

    previous = [f._meta.sqlalchemy_session for f in ALL_FACTORIES]
    for f in ALL_FACTORIES:
        f._meta.sqlalchemy_session = session
    try:
        yield
    finally:
        for f, prev in zip(ALL_FACTORIES, previous, strict=True):
            f._meta.sqlalchemy_session = prev


@contextmanager
def bound_factory_session() -> Iterator[Session]:
    """A session on the current engine, bound to every factory for the block, then closed.

    Owns the session as well as the binding: it creates it, binds it through
    :func:`bind_factories_to_session` (which restores the previous binding rather than
    nulling it) and closes it, because a caller that only borrowed the binding would
    still have to manage the session itself, and that is where hand-rolled versions
    diverge. The ``bound_factory_session`` fixture in tests/integration/conftest.py and
    the admin harnesses both come through here.
    """
    from src.core.database.database_session import get_engine

    session = Session(bind=get_engine())
    try:
        with bind_factories_to_session(session):
            yield session
    finally:
        session.close()


#: The models :func:`delete_tenant_rows` deletes by ``tenant_id``. ONE statement of what a
#: tenant's rows are, so a teardown and a before/after snapshot cannot disagree. The order
#: of the deletes comes from the foreign keys in the model metadata, not from this tuple. A table that is not listed loses
#: its rows with the tenant when its foreign key cascades; when it does not, the delete of
#: ``Tenant`` fails, and the model belongs here.
TENANT_SCOPED_MODELS = (
    Context,
    CreativeAssignment,
    WebhookDeliveryLog,
    Creative,
    PushNotificationConfig,
    MediaBuy,
    Product,
    Principal,
    PropertyTag,
    AdServerConnection,
    SigningKey,
    Publisher,
    AuditLog,
    User,
    TenantAuthConfig,
    Tenant,
)


def tenant_row_counts(session: Session, tenant_id: str) -> dict[str, int]:
    """How many rows of each tenant-scoped table *tenant_id* holds, by table name."""
    return {
        model.__tablename__: session.scalar(select(func.count()).select_from(model).filter_by(tenant_id=tenant_id))
        for model in TENANT_SCOPED_MODELS
    }


def tenant_rows(session: Session, tenant_id: str, models: Iterable[type[Base]]) -> tuple[list[tuple[Any, ...]], ...]:
    """Every column of each row *tenant_id* holds in *models*, model by model, in a stable order.

    For a before/after comparison of what a request may write. ``updated_at`` is left out:
    it moves with any write and says nothing a column does not.
    """
    return tuple(
        sorted(
            (
                tuple((key, getattr(row, key)) for key in model.__table__.columns.keys() if key != "updated_at")
                for row in session.scalars(select(model).filter_by(tenant_id=tenant_id))
            ),
            key=repr,
        )
        for model in models
    )


def delete_tenant(tenant_id: str) -> None:
    """Delete tenant *tenant_id* and its rows from the database the current engine points at."""
    from src.core.database.database_session import get_engine

    with Session(bind=get_engine()) as session:
        delete_tenant_rows(session, tenant_id)
        session.commit()


def delete_tenant_rows(session: Session, tenant_id: str) -> None:
    """Delete a test tenant and EVERY row that hangs off it. The caller commits.

    Children go first, explicitly: the ORM ``backref`` relationships carry no
    delete cascade, so an ORM ``session.delete(tenant)`` tries to NULL a child's
    ``tenant_id`` — which is half of its composite primary key. The FK's
    ``ON DELETE CASCADE`` only applies to a database-level delete.

    And the deployed schema does not have the cascade the models claim. In a database the
    migrations built, the ``tenant_id`` FK of ``products``, ``media_buys``, ``creatives``,
    ``users`` and ``audit_logs`` is ``NO ACTION``, while ``models.py`` declares
    ``ON DELETE CASCADE`` on each. That model/migration drift is a real, pre-existing bug
    (out of scope to fix here), and trusting the cascades the model metadata declares
    instead of the migrations is what would make this teardown silently incomplete. ``ad_server_connections``,
    ``property_tags``, ``pricing_options`` and ``contexts`` DO carry a real cascade in
    their creating migrations; they are deleted anyway, because an explicit delete of an
    already-cascaded row is a harmless no-op and depending on which half of a known
    drift is true is not.

    ``ObjectWorkflowMapping`` and ``WorkflowStep`` have no ``tenant_id`` at all, so
    they are reached through ``contexts``.

    The ORDER comes from the model metadata: ``reversed(Base.metadata.sorted_tables)``
    puts every table before the tables its foreign keys reference, so a new foreign key
    between two of these tables needs no edit here. Only the WHICH-rows predicate per
    table is stated by hand.
    """
    context_ids = select(Context.context_id).where(Context.tenant_id == tenant_id)
    step_ids = select(WorkflowStep.step_id).where(WorkflowStep.context_id.in_(context_ids))
    # ``media_packages`` has no tenant_id and its FK to media_buys carries no cascade,
    # so a created media buy's packages are reached through its buys.
    media_buy_ids = select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == tenant_id)
    # ``PricingOption`` is deliberately NOT deleted directly: the
    # ``prevent_empty_pricing_options`` trigger REFUSES to remove a product's last
    # pricing option while that product still exists, and explicitly allows the same
    # row to go via the product's cascade. The composite FK's ``ON DELETE CASCADE``
    # (migration c3b75d304773) is real, so deleting ``Product`` takes it.
    which_rows = {model.__table__: model.tenant_id == tenant_id for model in TENANT_SCOPED_MODELS}
    which_rows[ObjectWorkflowMapping.__table__] = ObjectWorkflowMapping.step_id.in_(step_ids)
    which_rows[WorkflowStep.__table__] = WorkflowStep.context_id.in_(context_ids)
    which_rows[MediaPackage.__table__] = MediaPackage.media_buy_id.in_(media_buy_ids)
    for table in reversed(Base.metadata.sorted_tables):
        if table in which_rows:
            session.execute(delete(table).where(which_rows[table]))


@contextmanager
def production_db_pointed_at(url: str) -> Iterator[None]:
    """Point production's cached DB engine at ``url`` for the block.

    The e2e counterpart of ``integration_db``'s engine repoint: over a live stack the
    test's factories must write to the SERVER's database, but the process's
    ``DATABASE_URL`` targets the in-process test base, so any production call made from
    the test (a Then step's read-back, a harness seeding through ``get_engine()``) would
    otherwise use a different database than the one the server reads. Repoints
    ``DATABASE_URL`` and resets the cached engine on entry, restores both on exit
    (mirrors tests/conftest_db.py). Entered by ``_db_scope_for`` in tests/bdd/conftest.py
    for every ``e2e_``-prefixed transport, ``e2e_admin`` included.
    """
    import os

    import src.core.context_manager as _context_manager_module
    from src.core.database.database_session import reset_engine

    original_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    reset_engine()
    _context_manager_module._context_manager_instance = None
    try:
        yield
    finally:
        if original_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_url
        reset_engine()
        _context_manager_module._context_manager_instance = None


def get_utc_now():
    """Get current UTC datetime for consistent timestamp creation."""
    return datetime.now(UTC)


def future_iso_date_range(days_ahead: int = 1, duration_days: int = 30) -> tuple[str, str]:
    """Return (start, end) ISO 8601 timestamps for tests that need future dates.

    Targets the ``YYYY-MM-DDTHH:MM:SSZ`` shape AdCP request validators accept.
    Starts at ``days_ahead`` from now and runs ``duration_days``.
    """
    start = datetime.now(UTC) + timedelta(days=days_ahead)
    end = start + timedelta(days=duration_days)
    return start.strftime("%Y-%m-%dT00:00:00Z"), end.strftime("%Y-%m-%dT23:59:59Z")


def create_tenant_with_timestamps(
    tenant_id: str, name: str, subdomain: str, billing_plan: str = "test", **kwargs: Any
) -> Tenant:
    """Create a Tenant object with proper timestamp fields.

    This helper ensures all Tenant objects are created with required
    created_at and updated_at fields, preventing NotNullViolation errors
    in tests.

    Args:
        tenant_id: Unique tenant identifier
        name: Human-readable tenant name
        subdomain: Subdomain for tenant routing
        billing_plan: Billing plan type (defaults to "test")
        **kwargs: Additional fields to pass to Tenant constructor

    Returns:
        Tenant object with proper timestamp fields

    Example:
        tenant = create_tenant_with_timestamps(
            tenant_id="test_tenant_001",
            name="Test Tenant",
            subdomain="test-tenant"
        )
    """
    now = datetime.now(UTC)

    # Ensure we have required timestamp fields
    kwargs.setdefault("created_at", now)
    kwargs.setdefault("updated_at", now)
    # A tenant declares the host it is served at. Defaulted here for the same reason the
    # timestamps are — a caller grading something else should not have to name it — and a
    # caller that IS grading the host passes its own.
    kwargs.setdefault("virtual_host", vhost_for(tenant_id))
    # A saved policy that checks no brief, as TenantFactory saves: a tenant with none serves
    # no products and takes no media buy (#2698). Pass ``advertising_policy=None`` for one
    # that has saved none.
    if "advertising_policy" not in kwargs:
        from tests.factories import AdvertisingPolicyFactory

        kwargs["advertising_policy"] = AdvertisingPolicyFactory(enabled=False)

    return Tenant(tenant_id=tenant_id, name=name, subdomain=subdomain, billing_plan=billing_plan, **kwargs)


def create_principal_with_platform_mappings(
    tenant_id: str,
    principal_id: str,
    name: str,
    access_token: str,
    platform_mappings: dict[str, Any] = None,
    **kwargs: Any,
) -> Principal:
    """Create a Principal object with valid platform mappings.

    This helper ensures Principal objects are created with proper
    platform_mappings that pass validation, using sensible defaults.

    Args:
        tenant_id: Associated tenant ID
        principal_id: Unique principal identifier
        name: Human-readable principal name
        access_token: Authentication token
        platform_mappings: Platform adapter mappings (defaults to mock adapter)
        **kwargs: Additional fields to pass to Principal constructor

    Returns:
        Principal object with valid platform mappings

    Example:
        principal = create_principal_with_platform_mappings(
            tenant_id="test_tenant_001",
            principal_id="test_principal_001",
            name="Test Principal",
            access_token="test_token_123"
        )
    """
    if platform_mappings is None:
        # Default to mock adapter with test advertiser
        platform_mappings = {"mock": {"advertiser_id": "test_advertiser"}}

    return Principal.with_token(
        plaintext_token_for(principal_id),
        tenant_id=tenant_id,
        principal_id=principal_id,
        name=name,
        platform_mappings=platform_mappings,
        **kwargs,
    )


def create_test_product(
    tenant_id: str, product_id: str, name: str, description: str, format_ids: list[dict] = None, **kwargs: Any
) -> Product:
    """Create a Product object with sensible test defaults.

    This helper ensures Product objects are created with all required
    fields and sensible defaults for testing.

    Args:
        tenant_id: Associated tenant ID
        product_id: Unique product identifier
        name: Product name
        description: Product description
        format_ids: List of FormatId dicts (defaults to display formats)
        **kwargs: Additional fields to pass to Product constructor

    Returns:
        Product object with test defaults

    Example:
        product = create_test_product(
            tenant_id="test_tenant_001",
            product_id="test_product_001",
            name="Test Display Product",
            description="Display advertising for testing"
        )
    """
    if format_ids is None:
        format_ids = [
            {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"},
            {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_728x90"},
        ]

    # Set sensible defaults for required fields
    kwargs.setdefault("targeting_template", {"geo": ["US"], "device": ["desktop", "mobile"]})
    kwargs.setdefault("delivery_type", "non_guaranteed")
    kwargs.setdefault("is_custom", False)

    return Product(
        tenant_id=tenant_id, product_id=product_id, name=name, description=description, format_ids=format_ids, **kwargs
    )


def seed_targeting_test_tenant(
    session,
    tenant_id: str,
    *,
    tenant_name: str = "Targeting Test Publisher",
    subdomain: str = "targeting-test",
    principal_id: str = "test_adv",
    principal_name: str = "Test Advertiser",
    access_token: str = "test_token_targeting",
    max_daily_package_spend: Decimal = Decimal("50000.00"),
    currency_code: str = "USD",
) -> None:
    """Seed the canonical targeting-test tenant, SET UP as the checklist defines it.

    Tenant + PropertyTag + CurrencyLimit + Principal, plus the two rows
    ``validate_setup_complete`` grades: an AuthorizedProperty, and an SSO config
    with setup mode off (single-tenant mode makes ``sso_configuration`` a
    critical task — see SetupChecklistService._check_critical_tasks).

    ``_create_media_buy_impl`` calls ``validate_setup_complete`` unconditionally.
    It used to be skipped for a caller that set the testing context's ``dry_run``;
    that channel is gone (a1b79d22d), so a tenant a create_media_buy test drives
    needs the real rows rather than a flag that bypassed the gate.

    Uses factory-boy factories per tests/CLAUDE.md (Pattern #8). Binds the passed
    session to factories for the duration of the call so callers outside the
    IntegrationEnv harness (e.g., bare get_db_session() blocks) can use it.
    Caller is responsible for adding products, pricing options, and committing.
    """
    from tests.factories import (
        CurrencyLimitFactory,
        PrincipalFactory,
        PropertyTagFactory,
        TenantAuthConfigFactory,
        TenantFactory,
    )

    with bind_factories_to_session(session):
        # TenantFactory's RelatedFactory creates a default USD CurrencyLimit, but we
        # need a different max_daily_package_spend, so build the tenant without the
        # auto-related currency and add our own.
        tenant = TenantFactory(
            tenant_id=tenant_id,
            name=tenant_name,
            subdomain=subdomain,
            auth_setup_mode=False,
        )
        session.flush()

        # Replace the auto-created CurrencyLimit with one that has the configured cap.
        session.execute(
            delete(CurrencyLimit).where(
                CurrencyLimit.tenant_id == tenant_id,
                CurrencyLimit.currency_code == currency_code,
            )
        )
        CurrencyLimitFactory(
            tenant=tenant,
            tenant_id=tenant_id,
            currency_code=currency_code,
            max_daily_package_spend=max_daily_package_spend,
        )
        PropertyTagFactory(
            tenant=tenant,
            tenant_id=tenant_id,
            tag_id="all_inventory",
            name="All Inventory",
            description="All inventory",
        )
        PrincipalFactory(
            tenant=tenant,
            principal_id=principal_id,
            name=principal_name,
            platform_mappings={"mock": {"advertiser_id": "mock_adv_1"}},
        )
        # The default publisher (the one create_test_db_product's products name) authorizes the
        # tenant in its stored adagents.json.
        from tests.factories.product import DEFAULT_PUBLISHER_DOMAIN
        from tests.factories.publisher import authorize_publishers

        authorize_publishers(tenant, DEFAULT_PUBLISHER_DOMAIN)
        TenantAuthConfigFactory(tenant=tenant, tenant_id=tenant_id, oidc_enabled=True)


def add_targeting_test_product(
    session,
    tenant_id: str,
    product_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    property_targeting_allowed: bool = False,
    rate: Decimal = Decimal("10.00"),
    currency: str = "USD",
) -> Product:
    """Add a Product + PricingOption pair sized for targeting integration tests.

    Uses factory-boy factories per tests/CLAUDE.md (Pattern #8). Caller must commit.
    """
    from sqlalchemy import select

    from tests.factories import PricingOptionFactory, ProductFactory

    with bind_factories_to_session(session):
        # Look up existing tenant so SubFactory doesn't try to create a new one.
        tenant = session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        product = ProductFactory(
            tenant=tenant,
            tenant_id=tenant_id,
            product_id=product_id,
            name=name or f"Product {product_id}",
            description=description or f"Test product {product_id}",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            delivery_type="guaranteed",
            targeting_template={},
            implementation_config={},
            property_targeting_allowed=property_targeting_allowed,
        )
        session.flush()

        PricingOptionFactory(
            product=product,
            pricing_model="cpm",
            rate=rate,
            currency=currency,
            is_fixed=True,
        )
        return product


def seed_media_buy_with_package(
    session,
    *,
    tenant_id: str,
    principal_id: str,
    product_id: str,
    media_buy_id: str = "mb_test",
    package_id: str = "pkg_test",
    budget: Decimal = Decimal("5000.00"),
) -> str:
    """Insert a MediaBuy + MediaPackage pair sized for update_media_buy tests.

    Uses factory-boy factories per tests/CLAUDE.md (Pattern #8). Caller must commit.
    Returns the media_buy_id for chaining.
    """
    from sqlalchemy import select

    from tests.factories import MediaBuyFactory, MediaPackageFactory

    with bind_factories_to_session(session):
        # Look up existing tenant + principal so SubFactory doesn't try to create them.
        tenant = session.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        principal = session.scalars(select(Principal).filter_by(tenant_id=tenant_id, principal_id=principal_id)).first()

        media_buy = MediaBuyFactory(
            tenant=tenant,
            principal=principal,
            media_buy_id=media_buy_id,
            tenant_id=tenant_id,
            principal_id=principal_id,
            order_name=f"Order {media_buy_id}",
            advertiser_name="Test Advertiser",
            start_date=(datetime.now(UTC) + timedelta(days=1)).date(),
            end_date=(datetime.now(UTC) + timedelta(days=30)).date(),
            budget=budget,
            currency="USD",
            status="pending_creatives",
            raw_request={"test": True},
        )
        MediaPackageFactory(
            media_buy=media_buy,
            package_id=package_id,
            budget=budget,
            package_config={"product_id": product_id},
        )
    return media_buy_id
