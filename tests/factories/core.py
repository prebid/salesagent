"""Factory_boy factories for core tenant-related models.

Factories: TenantFactory, CurrencyLimitFactory, PropertyTagFactory
Base: ParentRowsFactory, whose ParentRow declarations build a parent only when no key names it
Mixin: UpdatedInPlaceMixin, which updates the row a factory's key names instead of inserting a second
Helpers: set_adapter_test_behavior (persist adapter test-behavior to AdapterConfig),
get_or_create (idempotent factory seeding for shared-DB e2e_rest scenarios),
seed_property_tag_selection (the property-tag rows the admin product form requires)
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

import factory
from factory import LazyAttribute, RelatedFactory, Sequence, SubFactory

from src.adapters import mock
from src.core.database.models import (
    AdapterConfig,
    CreativeAgent,
    CurrencyLimit,
    GAMInventory,
    GAMLineItem,
    GAMOrder,
    PropertyTag,
    SignalsAgent,
    SyncJob,
    Tenant,
)
from src.core.schemas.advertising_policy import AdvertisingPolicy
from src.core.tenant_context import TenantContext


def get_or_create(env: Any, model: type, filters: dict[str, Any], create: Any):
    """Idempotent factory seeding for shared-DB (e2e_rest) BDD scenarios.

    Over e2e_rest all scenarios share one live-server database, so a prior
    scenario's row (same PK) can survive into this one — the per-scenario
    ``_reset_e2e_db`` and the env's factory session don't reliably target the
    same connection — and a plain factory insert hits a UniqueViolation
    (jdy1-M3, #1418). Look the row up on the env's factory session first and
    reuse it. On in-process transports each test gets a rolled-back DB, the
    lookup misses, and this behaves exactly like calling the factory.

    ``create`` is a zero-arg callable running the factory, so lookup keys and
    factory kwargs stay independent (e.g. Principal filters use ``tenant_id``
    while ``PrincipalFactory`` takes the ``tenant`` object).
    """
    session = getattr(env, "_session", None)
    if session is not None:
        existing = _row_named(session, model, filters)
        if existing is not None:
            return existing
    return create()


def _row_named(session: Any, model: type, filters: Mapping[str, Any]) -> Any:
    """The first *model* row on *session* whose columns equal *filters*; None when there is none."""
    from sqlalchemy import select

    return session.scalars(select(model).filter_by(**filters)).first()


def updated_in_place(session: Any, model_class: type, key: Any, fields: dict[str, Any]) -> Any:
    """The *model_class* row *key* names, set to *fields* and committed; None when there is none.

    For a factory whose key names a row another factory already created: a caller naming that
    row is asking for it, and inserting a second is an IntegrityError. *key* is the primary key,
    or a mapping of the columns of a unique key.

    A field *model_class* doesn't have is refused, as SQLAlchemy's constructor refuses it on the
    insert path: set on an existing row it would land as an attribute nothing reads, so a test
    naming a column that no longer exists would pass its setup and fail somewhere unrelated.

    Raises:
        TypeError: A field names no attribute of *model_class*.
    """
    for field in fields:
        if not hasattr(model_class, field):
            raise TypeError(f"{field!r} is an invalid keyword argument for {model_class.__name__}")
    if session is None:
        return None
    existing = _row_named(session, model_class, key) if isinstance(key, Mapping) else session.get(model_class, key)
    if existing is None:
        return None
    for field, value in fields.items():
        setattr(existing, field, value)
    session.commit()
    return existing


class UpdatedInPlaceMixin:
    """A factory whose ``_in_place_key`` names a row that may already exist: that row is updated, or one is inserted.

    A caller naming a row another factory already created is asking for THAT row; inserting a
    second is an IntegrityError, not a second row. The row is set to the fields the caller
    states and returned. Relationships are left alone: the key columns already name the parent,
    so only column (and property) fields are set. Put it before the factory base in the bases.
    """

    @classmethod
    def _in_place_key(cls, kwargs: Mapping[str, Any]) -> Any:
        """The primary key, or a mapping of the columns of a unique key, that *kwargs* name."""
        raise NotImplementedError

    @classmethod
    def _create(cls, model_class: type, *args: Any, **kwargs: Any) -> Any:
        from sqlalchemy import inspect

        relationships = inspect(model_class).relationships.keys()
        fields = {field: value for field, value in kwargs.items() if field not in relationships}
        session = cls._meta.sqlalchemy_session
        existing = updated_in_place(session, model_class, cls._in_place_key(kwargs), fields)
        return existing if existing is not None else super()._create(model_class, *args, **kwargs)


def tenant_subdomain(tenant_id: str) -> str:
    """A DNS-legal label for the ``Tenant.subdomain`` column.

    The column is NOT NULL and UNIQUE, so every seeded tenant needs a value, and DNS
    labels carry no underscores — so a tenant_id's underscores map to hyphens.

    NOTHING ROUTES BY IT. A request names its tenant by ``Host``, matched against
    ``tenants.virtual_host``, or by ``x-adcp-tenant`` carrying the tenant id verbatim.
    The admin UI is the only reader left.
    """
    return f"pub-{tenant_id}".replace("_", "-")


def tenant_virtual_host(tenant_id: str) -> str:
    """A ``Tenant.virtual_host`` named after *tenant_id*, for a tenant whose id is unique where it is stored.

    ``TenantFactory``'s own host is a ``Sequence``, which restarts with each process: in a
    database that other runs and suites also write (the e2e stack's), it repeats a host that
    is already there. A tenant id from ``mint_id`` is unique there, and so is this host.
    """
    return f"{tenant_subdomain(tenant_id)}.example.com"


class InTenant(Protocol):
    """A row that lives in one tenant, such as a sibling parent another parent is built beside."""

    @property
    def tenant(self) -> Tenant: ...


def _tenant_of(row: Tenant | InTenant) -> Tenant:
    """The tenant *row* lives in. A tenant row is its own."""
    return row if isinstance(row, Tenant) else row.tenant


def _either(columns: Iterable[str], name: str) -> str:
    """What a refusal asks a caller to pass: *columns*, or the parent *name* itself."""
    return f"{' and '.join(columns)}, or {name}"


class ParentRow(factory.Maybe):
    """A parent row built by *parent*, a factory or its dotted path, only when the caller names none of its *keys*.

    factory_boy evaluates every declaration, ``Meta.exclude`` included, so a plain parent
    ``SubFactory`` commits its row even when the caller passes the parent's id instead (#2658).
    *keys* are the columns the row copies from this parent: passing any of them names the
    parent, so it is not built. *derived* maps each other column the row reads off this parent
    to the function that reads it: passing one does not name the parent, and a caller may set
    one beside the parent. :class:`ParentRowsFactory` fills the keys, and each derived column the
    caller left unset, from a parent the factory built or the caller passed.

    *within* names the sibling parent whose tenant a row built here goes in.
    """

    def __init__(
        self,
        keys: tuple[str, ...],
        parent: type | str,
        *,
        within: str | None = None,
        derived: Mapping[str, Callable[[Any], Any]] | None = None,
    ) -> None:
        routing = (
            {} if within is None else {"tenant": LazyAttribute(lambda o: _tenant_of(getattr(o.factory_parent, within)))}
        )
        super().__init__(
            LazyAttribute(lambda o: self.named(lambda key: getattr(o, key, None))),
            yes_declaration=None,
            no_declaration=SubFactory(parent, **routing),
        )
        self.keys = keys
        self.within = within
        self.derived: dict[str, Callable[[Any], Any]] = dict(derived or {})

    @property
    def columns(self) -> tuple[str, ...]:
        """Every column a caller who names this parent passes: its keys, then its derived columns."""
        return (*self.keys, *self.derived)

    def named(self, value_of: Callable[[str], Any]) -> bool:
        """Whether the caller names this parent, given *value_of*, which returns a key's value or ``None``."""
        return any(value_of(key) is not None for key in self.keys)


class ParentRowsFactory(factory.alchemy.SQLAlchemyModelFactory):
    """Base for a factory whose parents are :class:`ParentRow` declarations.

    A factory states each parent, and the columns the row takes from it, once, and two hooks read
    that declaration. ``_generate`` runs before factory_boy resolves any declaration, so a call it
    refuses writes nothing. It raises a ``TypeError`` that names what to pass when a call:

    - names a parent by only some of its columns;
    - passes a parent together with any of its keys;
    - names or passes a parent beside the *within* sibling the factory would build;
    - leaves a parent to be built beside its *within* sibling named by id;
    - passes a parent from another tenant than its *within* sibling's.

    A parent factory that a ``SubFactory`` runs skips ``_generate``; its declaration routes it
    instead. ``_adjust_kwargs`` fills the columns from a parent the factory built or the caller
    passed: factory_boy calls it before it removes the ``Meta.exclude`` names, so that parent is
    still in ``kwargs``.
    """

    class Meta:
        abstract = True

    @classmethod
    def _parent_rows(cls) -> dict[str, ParentRow]:
        return {name: row for name, row in cls._meta.declarations.items() if isinstance(row, ParentRow)}

    @classmethod
    def _generate(cls, strategy: str, params: dict[str, Any]) -> Any:
        parents = cls._parent_rows()
        built = {name for name, row in parents.items() if name not in params and not row.named(params.get)}
        for name, row in parents.items():
            cls._refuse(name, row, parents, built, params)
        return super()._generate(strategy, params)

    @classmethod
    def _refuse(
        cls, name: str, row: ParentRow, parents: dict[str, ParentRow], built: set[str], params: dict[str, Any]
    ) -> None:
        """Raise the ``TypeError`` for a call that cannot take parent *name* as the call states it."""

        def refusal(problem: str) -> TypeError:
            return TypeError(f"{cls.__name__} {problem}")

        parent = params.get(name)
        given = [key for key in row.keys if params.get(key) is not None]
        if parent is not None and given:
            raise refusal(f"names its {name} twice: pass {_either(given, name)}")
        if row.within is not None:
            outer = params.get(row.within)
            if name not in built and row.within in built:
                raise refusal(
                    f"builds no {row.within} beside a given {name}: pass {_either(parents[row.within].columns, row.within)}"
                )
            if name in built and row.within not in built and outer is None:
                raise refusal(f"builds no {name} beside a {row.within} named by id: pass {_either(row.columns, name)}")
            # A sibling named by id names the row's tenant_id among its keys.
            tenant_id = params.get("tenant_id") if outer is None else outer.tenant_id
            if parent is not None and tenant_id is not None and parent.tenant_id != tenant_id:
                raise refusal(
                    f"takes a {name} from tenant {parent.tenant_id} into tenant {tenant_id}: "
                    f"pass a {name} in tenant {tenant_id}"
                )
        missing = [column for column in row.columns if params.get(column) is None]
        if name not in built and parent is None and missing:
            raise refusal(f"builds no {name} here: pass {_either(missing, name)}")

    @classmethod
    def _adjust_kwargs(cls, **kwargs: Any) -> dict[str, Any]:
        for name, row in cls._parent_rows().items():
            parent = kwargs.get(name)
            if parent is None:
                # Removed, never passed as ``None``: on a relationship, ``None`` says the row has
                # no parent, and SQLAlchemy blanks the foreign key at flush.
                kwargs.pop(name, None)
                continue
            for key in row.keys:
                kwargs[key] = getattr(parent, key)
            for column, read in row.derived.items():
                if kwargs.get(column) is None:
                    kwargs[column] = read(parent)
        return kwargs


class TenantFactory(factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = Tenant
        sqlalchemy_session = None  # Bound dynamically by IntegrationEnv
        sqlalchemy_session_persistence = "commit"

    tenant_id = Sequence(lambda n: f"tenant_{n:04d}")
    name = LazyAttribute(lambda o: f"Test Publisher {o.tenant_id}")
    subdomain = LazyAttribute(lambda o: tenant_subdomain(o.tenant_id))
    #: Its OWN column with its OWN sequence, not derived from tenant_id or subdomain.
    #: This directory's guide says why: deriving one independent column from another
    #: invents a shape constraint on the source and then needs normalization and rules to
    #: hold it up — which is exactly the history ``tenant_subdomain`` above carries.
    #:
    #: Set BY DEFAULT so the suite resolves its tenant the way a DEPLOYMENT does: from the
    #: ``Host``, against ``tenants.virtual_host``. Production nginx derives
    #: ``x-adcp-tenant`` from the host (``nginx-multi-tenant.conf``: ``map $host $tenant``)
    #: and no caller sends it, so a suite where every caller asserts the header itself
    #: grades a path no deployment runs. It also left the virtual_host branches unexecuted
    #: — which is how a tenant host reached ``publisher_properties[].publisher_domain``
    #: with a port in it and failed every product, graded by nothing.
    #:
    #: A ``.example.com`` name, so the value is a domain wherever one is expected.
    virtual_host = Sequence(lambda n: f"vhost-{n:04d}.example.com")
    is_active = True
    billing_plan = "standard"
    # Auto-approval by default: the Tenant model's column default is True
    # (production-safe), but factory tenants back tests whose success paths
    # assume a synchronous create_media_buy. The live e2e server reads this ROW
    # (in-process transports mock the adapter, so the gate never fires there),
    # and with True every e2e_rest create takes the manual-approval path and
    # returns CreateMediaBuySubmitted with no media_buy_id. Mirrors the seeded
    # demo tenant (scripts/setup/demo_tenant.py, human_review_required=False).
    # Manual-approval scenarios opt IN explicitly via Given steps
    # (tests/bdd/steps/generic/given_media_buy.py) or per-test overrides.
    human_review_required = False
    authorized_emails = factory.LazyFunction(lambda: ["test@example.com"])
    authorized_domains = factory.LazyFunction(lambda: ["example.com"])
    # #1592 T1a: no capability blocks declared by default, so a factory tenant
    # reproduces the pre-declaration capabilities wire. Scenarios opt in through
    # CapabilitiesEnv.declare_capabilities(), never by overriding this directly.
    capability_declarations = None
    # A saved policy that checks no brief, so the tenant serves products (#2698). Checks on
    # also need an AI configuration of the seller's own, so scenarios that grade the check
    # opt in; pass ``advertising_policy=None`` for a tenant that has saved none.
    advertising_policy = SubFactory("tests.factories.core.AdvertisingPolicyFactory", enabled=False)

    @classmethod
    def make_tenant(cls, tenant_id: str = "test_tenant", **overrides: Any) -> TenantContext:
        """Build a TenantContext without DB persistence, the type the resolver hands on.

        Uses same defaults as TenantFactory fields.
        Pass **overrides for domain fields (approval_mode, gemini_api_key, etc).
        """
        # Overrides win over the defaults rather than colliding with them. Spelling the
        # defaults as keyword arguments meant passing name= or virtual_host=
        # raised "got multiple values for keyword argument", so a caller holding a whole
        # tenant dict could not hand it over — which is what made ``tenant={...}`` a dead
        # end at every call site.
        return TenantContext(
            **{
                "tenant_id": tenant_id,
                "name": f"Test Publisher {tenant_id}",
                # A tenant always declares a host, so the projection requires one. Derived
                # from the tenant_id here so two contexts built in one test differ, the way
                # the ORM factory's Sequence does.
                "virtual_host": tenant_virtual_host(tenant_id),
                "advertising_policy": AdvertisingPolicyFactory(enabled=False),
                **overrides,
            }
        )

    # Auto-create required CurrencyLimit (USD) for budget validation
    currency_usd = RelatedFactory(
        "tests.factories.core.CurrencyLimitFactory",
        factory_related_name="tenant",
    )
    #: The settings of the tenant's ad server: the mock's unless a test names another adapter's,
    #: ``TenantFactory(ad_server=gam.Settings(...))``. ``ad_server=None`` is a tenant that has
    #: chosen no ad server. A record naming an ad server this seller doesn't run is not settings,
    #: so a test that needs one writes it after (``AdapterConfigFactory(adapter_type=...)``).
    ad_server = factory.LazyFunction(mock.Settings)

    @classmethod
    def _create(cls, model_class: type, *args: Any, **kwargs: Any) -> Any:
        """Create the tenant the way production does (``tenant_provisioning.add_tenant``), with the
        records a real tenant comes with, so a scenario never runs against one production can't
        create (salesagent-8mynh)."""
        from src.services.tenant_provisioning import add_tenant

        settings = kwargs.pop("ad_server")
        session = cls._meta.sqlalchemy_session
        tenant = model_class(*args, **kwargs)
        add_tenant(session, tenant, settings)
        session.commit()
        return tenant

    @classmethod
    def _build(cls, model_class: type, *args: Any, **kwargs: Any) -> Any:
        """An unsaved tenant, holding its unsaved ad-server record as a saved one would."""
        from src.core.adapter_factory import adapter_id_of

        settings = kwargs.pop("ad_server")
        tenant = super()._build(model_class, *args, **kwargs)
        if settings is not None:
            AdapterConfigFactory.build(tenant=tenant, adapter_type=adapter_id_of(settings), settings=settings)
        return tenant


class AdvertisingPolicyFactory(factory.Factory):
    """A complete ``AdvertisingPolicy``, the only shape ``tenants.advertising_policy`` stores.

    The model has no defaults, so a test that hand-writes a policy writes every key or fails
    to load. This factory holds the one complete shape: checks on, nothing prohibited, no
    manual review, no description. Override the fields the test grades.
    """

    class Meta:
        model = AdvertisingPolicy

    enabled = True
    require_manual_review = False
    prohibited_advertisers = factory.LazyFunction(list)
    prohibited_categories = factory.LazyFunction(list)
    prohibited_tactics = factory.LazyFunction(list)
    default_prohibited_categories = factory.LazyFunction(list)
    default_prohibited_tactics = factory.LazyFunction(list)
    description = None


class CurrencyLimitFactory(factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = CurrencyLimit
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    currency_code = "USD"
    min_package_budget = Decimal("100.00")


class AdapterConfigFactory(UpdatedInPlaceMixin, factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = AdapterConfig
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    class Params:
        #: The adapter's settings (its module's ``Settings``), stored as the record's document;
        #: the adapter's defaults when not given. A record names one adapter, and holds that
        #: adapter's settings.
        settings = None

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    adapter_type = "mock"
    config_json = LazyAttribute(lambda o: o.settings)

    @classmethod
    def _adjust_kwargs(cls, **kwargs: Any) -> dict[str, Any]:
        # No settings given: a new record takes the column's default (``{}``, the adapter's
        # defaults), and a record updated in place keeps the settings it holds.
        if kwargs.get("config_json") is None:
            kwargs.pop("config_json", None)
        return kwargs

    @classmethod
    def _create(cls, model_class: type, *args: Any, **kwargs: Any) -> Any:
        # With no settings given, the record names its adapter as the operator's choice does
        # (``adapter_factory.settings_for_edit``): one that already names it keeps its settings,
        # and any other holds the adapter's defaults. Written here rather than through the store,
        # which refuses the unknown adapter a scenario may name.
        if "config_json" not in kwargs:
            stored = cls._meta.sqlalchemy_session.get(model_class, kwargs["tenant_id"])
            keeps = stored is not None and stored.adapter_type == kwargs["adapter_type"]
            kwargs["config_json"] = stored.config_json if keeps else {}
        return super()._create(model_class, *args, **kwargs)

    @classmethod
    def _build(cls, model_class: type, *args: Any, **kwargs: Any) -> Any:
        # An unsaved record holds the adapter's defaults, as a stored one does (the column's
        # default); the database is not there to supply it.
        kwargs.setdefault("config_json", {})
        return super()._build(model_class, *args, **kwargs)

    # ``tenant_id`` is the primary key, and ``TenantFactory`` already creates the record every
    # production tenant has (``tenant_provisioning.add_tenant``): a caller naming a tenant is
    # asking for THAT record.
    @classmethod
    def _in_place_key(cls, kwargs: Mapping[str, Any]) -> Any:
        return kwargs["tenant_id"]


class GAMInventoryFactory(ParentRowsFactory):
    class Meta:
        model = GAMInventory
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = ParentRow(("tenant_id",), TenantFactory)
    inventory_type = "ad_unit"
    inventory_id = Sequence(lambda n: f"au_{n:04d}")
    name = LazyAttribute(lambda o: f"Ad Unit {o.inventory_id}")
    path = LazyAttribute(lambda o: [o.name])
    status = "ACTIVE"
    inventory_metadata = LazyAttribute(
        lambda o: {
            "parent_id": None,
            "has_children": False,
            "ad_unit_code": f"code_{o.inventory_id}",
            "sizes": [{"width": 300, "height": 250}],
        }
    )


class GAMOrderFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A GAM order an orders sync stored."""

    class Meta:
        model = GAMOrder
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    order_id = Sequence(lambda n: f"{8000000 + n}")
    name = LazyAttribute(lambda o: f"Order {o.order_id}")
    status = "APPROVED"


class GAMLineItemFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A GAM line item an orders sync stored."""

    class Meta:
        model = GAMLineItem
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    line_item_id = Sequence(lambda n: f"{9000000 + n}")
    order_id = Sequence(lambda n: f"{8000000 + n}")
    name = LazyAttribute(lambda o: f"Line Item {o.line_item_id}")
    status = "DELIVERING"
    line_item_type = "STANDARD"


class SyncJobFactory(factory.alchemy.SQLAlchemyModelFactory):
    """An inventory sync the admin UI started a moment ago, still running and reporting progress."""

    class Meta:
        model = SyncJob
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    sync_id = Sequence(lambda n: f"sync_{n:04d}")
    adapter_type = "google_ad_manager"
    sync_type = "inventory"
    status = "running"
    started_at = factory.LazyFunction(lambda: datetime.now(UTC))
    triggered_by = "admin_ui"
    # A running sync with progress is never taken for a dead one (start_inventory_sync_background).
    progress = factory.LazyFunction(lambda: {"phase": "Starting"})


class PropertyTagFactory(factory.alchemy.SQLAlchemyModelFactory):
    class Meta:
        model = PropertyTag
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    tag_id = Sequence(lambda n: f"tag_{n:04d}")
    name = LazyAttribute(lambda o: f"Tag {o.tag_id}")
    description = LazyAttribute(lambda o: f"Description for {o.name}")


def seed_property_tag_selection(tenant: Tenant, env: Any = None) -> str:
    """Seed what the admin product form's property picker requires, and return its value.

    The product-create handler refuses a ``selected_property_tags`` entry that no
    authorized property of that publisher carries, so posting the form needs the tenant's
    ``all_inventory`` tag and a publisher whose stored adagents.json authorizes a property
    tagged with it. The
    return value is the ``"<publisher_domain>:all_inventory"`` string the picker submits.

    ``env`` is a BDD harness env, so the tag is reused when a prior scenario left it in the
    shared e2e_rest database (:func:`get_or_create`). A test with its own rolled-back
    database passes none, and the tag is created.
    """
    get_or_create(
        env,
        PropertyTag,
        {"tenant_id": tenant.tenant_id, "tag_id": "all_inventory"},
        lambda: PropertyTagFactory(tenant=tenant, tag_id="all_inventory", name="All Inventory"),
    )
    from tests.factories.publisher import PublisherFactory, authorize_properties

    # A publisher of its own per call, so two calls give a product two publishers.
    publisher = authorize_properties(
        tenant, PublisherFactory(tenant=tenant).domain, [("tagged_home", ("all_inventory",))]
    )
    return f"{publisher.domain}:all_inventory"


class CreativeAgentFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A stored creative-agent row — the operator configuration a probe dials.

    Every column the dial reads (``auth_type``/``auth_credentials``,
    ``auth_header``, ``timeout``) is a plain default here rather than a
    generated one, so a test that cares about one of them sets exactly that one
    and the rest stay boring.
    """

    class Meta:
        model = CreativeAgent
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    agent_url = Sequence(lambda n: f"https://creative-{n:04d}.example.com/mcp")
    name = Sequence(lambda n: f"Creative Agent {n:04d}")
    enabled = True
    priority = 10
    auth_type = None
    auth_header = None
    auth_credentials = None
    timeout = 30


class SignalsAgentFactory(factory.alchemy.SQLAlchemyModelFactory):
    """A stored signals-agent row. Mirrors :class:`CreativeAgentFactory`."""

    class Meta:
        model = SignalsAgent
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = SubFactory(TenantFactory)
    tenant_id = LazyAttribute(lambda o: o.tenant.tenant_id)
    agent_url = Sequence(lambda n: f"https://signals-{n:04d}.example.com/mcp")
    name = Sequence(lambda n: f"Signals Agent {n:04d}")
    enabled = True
    auth_type = None
    auth_header = None
    auth_credentials = None
    forward_promoted_offering = True
    timeout = 30


def stand_in_gam_settings(**fields: Any) -> Any:
    """GAM's settings for a tenant on the stand-in network: network 123456 and an OAuth token.

    The token makes the adapter constructible (it refuses settings with no credential), and is
    encrypted as GAM's settings store it, so ``ENCRYPTION_KEY`` must be set. *fields* override.
    """
    from src.adapters import gam
    from src.adapters.gam.settings import OAuth

    return gam.Settings(**{"network_code": "123456", "auth": OAuth.for_token("test_refresh_token"), **fields})


def set_adapter_type(env: Any, tenant_id: str, adapter_type: str, settings: Any = None) -> AdapterConfig:
    """Point a tenant's ``AdapterConfig`` at *adapter_type*, with that adapter's *settings* (BDD/E2E support).

    The adapter factory (``src.core.adapter_factory``) reads this record as the one source
    for a tenant's ad server, so writing a name outside ``ADAPTERS`` reproduces an
    ordinary operator misconfiguration: the factory refuses it with
    ``AdCPConfigurationError``. That is a real production state, which is why the
    capability-degradation scenarios use it instead of a fault-injection flag.

    Written through ``AdapterConfigFactory``, which updates the tenant's record in place.
    """
    row = AdapterConfigFactory(
        tenant=env.get_session().get(Tenant, tenant_id), adapter_type=adapter_type, settings=settings
    )
    env._commit_factory_data()
    return row


def delete_adapter_config(session: Any, tenant_id: str) -> None:
    """Delete a tenant's ``AdapterConfig`` record on *session*; the caller commits (BDD/E2E support).

    A tenant with no record has no ad server configured, which the adapter factory refuses
    with ``AdCPConfigurationError`` wherever it builds an adapter.
    """
    row = session.get(AdapterConfig, tenant_id)
    if row is not None:
        session.delete(row)


def remove_adapter_config(env: Any, tenant_id: str) -> None:
    """Delete a tenant's ``AdapterConfig`` record on *env*'s session and commit it (BDD/E2E support)."""
    delete_adapter_config(env.get_session(), tenant_id)
    env._commit_factory_data()


def set_adapter_test_behavior(env: Any, tenant_id: str, **behavior: Any) -> AdapterConfig:
    """Upsert the mock adapter's ``test_behavior`` for a tenant (BDD/E2E support).

    The Docker-hosted mock adapter raises the faults its settings' ``test_behavior`` names
    (``src.adapters.mock.settings.TestBehavior``: ``fail_on_create``, ``fail_on_update``,
    ``fail_on_update_action``, ``fail_on_upload``, ``rate_limit_retry_after``, ``recovery``,
    ``reject_on_create``/``rejection_reason``). ``manual_approval_required`` is the mock's
    own setting, beside ``test_behavior``. In-process transports use the env's MagicMock
    adapter directly and ignore this row; it exists so the same BDD Given steps also drive
    the real adapter over E2E.

    Merges ``behavior`` into the mock's stored settings; a tenant with no record gets a mock
    record. A tenant on another ad server takes ``manual_approval_required`` only, a setting
    every adapter has. Factory-based upsert -- no raw model construction in step bodies.
    """
    from src.adapters import mock
    from src.adapters.mock.settings import TestBehavior
    from src.core.adapter_factory import settings_of, stored_settings

    session = env.get_session()
    row = session.get(AdapterConfig, tenant_id)
    if row is not None and row.adapter_type != mock.ID:
        # Another ad server: manual approval is a setting every adapter has, and the fault
        # knobs are the mock's alone.
        assert set(behavior) <= {"manual_approval_required"}, (
            f"test_behavior is the mock's; {tenant_id} names {row.adapter_type}"
        )
        other = stored_settings(row)
        other.manual_approval_required = bool(behavior.get("manual_approval_required", other.manual_approval_required))
        row = AdapterConfigFactory(tenant=session.get(Tenant, tenant_id), adapter_type=row.adapter_type, settings=other)
        env._commit_factory_data()
        return row
    settings = settings_of(mock, row) if row is not None else mock.Settings()
    if "manual_approval_required" in behavior:
        # The mock's own setting, not a fault knob.
        settings.manual_approval_required = bool(behavior.pop("manual_approval_required"))
    if behavior:
        current = settings.test_behavior.model_dump(exclude_unset=True) if settings.test_behavior else {}
        settings.test_behavior = TestBehavior(**{**current, **behavior})
    row = AdapterConfigFactory(tenant=session.get(Tenant, tenant_id), adapter_type=mock.ID, settings=settings)
    env._commit_factory_data()
    return row
