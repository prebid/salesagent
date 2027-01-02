"""The one factory that builds every ad-server adapter (#2523, RFC #2529 §3).

Core reaches an ad server two ways, and both end in :func:`_build`:

* **Through a product.** :func:`get_adapter` is the one way to one adapter: an identity and a
  product give the adapter that serves the product. A buy has no adapter of its own: its
  packages book products, and :class:`BuyAdapters` asks :func:`get_adapter` for each product and
  groups the buys by the adapter they got (:class:`BuyGroup`).
* **Through a tenant.** :func:`seller_connections` answers ALL of a seller's ad-server
  connections, never one: a seller-wide answer is a union over them, and seller work runs on
  each (:func:`configured_connections`, :meth:`AdServerConnection.seller_adapter`). An operator
  route that works on one connection (the sync routes, the GAM pages) asks
  :func:`route_connection`, which answers it configured, and a setup route that reads the
  settings stored before setup is finished asks :func:`stored_connection`. Neither picks one of
  several.

The ``adapter_config`` record is the one source for which ad server a tenant uses; the legacy
``ad_server`` column of ``tenants`` is not mapped. :meth:`AdServerConnection._of` is the one gate
every connection is built through, and only this module calls it. It answers the seller's
connection or raises ``TenantNotConfiguredError`` (``CONFIGURATION_ERROR``): for a tenant with no record, as
:class:`UnknownAdServerError` for a record naming no registered adapter, and as
:class:`UnreadableSettingsError` for settings that do not validate. Nothing catches the refusal to
answer in the seller's place: a tool's boundary answers it, an operator page or a job names it
with :func:`seller_refusal`, and there is no fallback to the mock adapter.

Each adapter sits on one connection, named by a :data:`ConnectionKey`. The key is the tenant until
the connections land (#2890); then it is the product's connection. Only this module turns a tenant
or its record into a connection or settings, so for that #2890 changes :func:`_key`,
:meth:`AdServerConnection.of_product`, :func:`seller_connections`, :func:`seller_ad_servers` and
:func:`settings_for_edit` here, and each route that asks :func:`route_connection` or
:func:`stored_connection` names the connection it acts on instead. The record's id as host pages
show it and branch on it (``Tenant.adapter_type``, #2930-#2934) changes with them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from typing import TYPE_CHECKING, Any, ClassVar, NewType, overload

from src.adapters import ADAPTERS, mock
from src.adapters.base import AdapterCapabilities, AdapterModule, AdapterSettings, AdServerAdapter, InventorySync
from src.core.database.repositories.adapter_config import (
    AdapterConfigRepository,
    read_active_sellers,
    read_adapter_config,
    unsaved_record,
)
from src.core.errors.details import ConfigurationDetails, EntityRefDetails
from src.core.exceptions import (
    AdCPConfigurationError,
    AdCPInternalError,
    AdCPPersistedStateError,
)
from src.core.operator_errors import (
    AdServerNotAvailable,
    AdServerNotChosen,
    AdServerNotConfigured,
    AdServerOperationUnsupported,
    AnotherAdServerChosen,
    OperatorRefusal,
)

if TYPE_CHECKING:
    from src.core.database.models import AdapterConfig, MediaBuy, Product, Tenant
    from src.core.database.repositories.uow import AdminCreativeUoW, MediaBuyUoW
    from src.core.resolved_identity import PublicIdentity, ResolvedIdentity

logger = logging.getLogger(__name__)

ConnectionKey = NewType("ConnectionKey", str)
"""Names the ad-server connection an adapter talks to: the tenant id until #2890, then the connection."""

Adapter = AdServerAdapter[Any]
"""An adapter the factory built; which one is the record's business, never the caller's."""


# THE SELLER-CONNECTION REFUSALS. The factory is their one raiser. Each declares both faces: the
# buyer's, CONFIGURATION_ERROR through its ``AdCPConfigurationError`` base (seller-side setup the
# buyer cannot supply, terminal in the pinned enum); and the operator's, ``OPERATOR``, the refusal
# a page or a job names it by (:func:`seller_refusal`). The tenant id travels in ``details``.


class TenantNotConfiguredError(AdCPConfigurationError):
    """A tenant has no ad server: no ``adapter_config`` record."""

    OPERATOR: ClassVar[type[OperatorRefusal]] = AdServerNotChosen

    def __init__(self, tenant_id: str, *, internal_detail: BaseException | None = None) -> None:
        self.tenant_id = tenant_id
        super().__init__(details=ConfigurationDetails(tenant_id=tenant_id), internal_detail=internal_detail)


class UnknownAdServerError(TenantNotConfiguredError):
    """A tenant's record names an ad server the adapter registry doesn't hold.

    Its own operator face (``AdServerNotAvailable``), since "no adapter configured" is false for a
    record that names one.
    """

    OPERATOR = AdServerNotAvailable


class UnreadableSettingsError(TenantNotConfiguredError):
    """A tenant's stored settings do not validate with its adapter's ``Settings``: an ad server not configured.

    The validation error travels as ``internal_detail``; the operator is told to configure the ad
    server (``AdServerNotConfigured``).
    """

    OPERATOR = AdServerNotConfigured


#: What an operator page or a job catches to name a refused seller (:func:`seller_refusal`): the
#: factory's refusals of the seller's connection, and a refusal that is an operator's already.
SELLER_REFUSALS = (TenantNotConfiguredError, OperatorRefusal)


def get_adapter(identity: ResolvedIdentity, product: Product, *, sandbox: bool | None = None) -> Adapter:
    """The adapter that serves *product*, acting for *identity*: the one way to one adapter.

    Reads the product's connection through the product's own relationships, on the session the
    product was loaded on, so it opens no session of its own: a caller holding a unit of work
    loads the product through that unit and calls this while the unit is open (#1644, #2647).
    *sandbox* is as :meth:`AdServerConnection.adapter` takes it.

    Raises:
        TenantNotConfiguredError: The product's connection is refused (:meth:`AdServerConnection._of`).
    """
    return AdServerConnection.of_product(product).adapter(identity, sandbox=sandbox)


@dataclass(frozen=True)
class AdServerConnection:
    """One ad-server connection of the seller: what a tenant's record is, once the gate accepts it.

    ``adapter_class`` answers the class-level facts (capabilities, creative formats, default
    channels and delivery measurement); :meth:`adapter` builds the adapter for a caller. The gate
    resolves the class from the record's id alone, so the class-level facts answer for a seller
    whose stored settings do not validate, as for one whose settings are incomplete: readiness
    refuses it where its settings are needed (:attr:`settings`, :attr:`configured`).
    """

    key: ConnectionKey
    adapter_class: type[Adapter]
    _config: AdapterConfig

    @classmethod
    def _of(cls, tenant_id: str, config: AdapterConfig | None) -> AdServerConnection:
        """*tenant_id*'s connection, from the record *config* this module read: THE gate.

        Raises:
            TenantNotConfiguredError: *config* is ``None``, or names no registered adapter
                (:class:`UnknownAdServerError`).
        """
        if config is None:
            raise TenantNotConfiguredError(tenant_id)
        return cls(key=ConnectionKey(tenant_id), adapter_class=_module(config).Adapter, _config=config)

    @classmethod
    def of_product(cls, product: Product) -> AdServerConnection:
        """The connection *product* sits on: the one product-to-connection lookup.

        Read through the product's relationships, on the session it was loaded on (:func:`get_adapter`).

        Raises:
            TenantNotConfiguredError: As :meth:`_of`.
        """
        return cls._of(product.tenant_id, product.tenant.adapter_config)

    @classmethod
    def unsaved(cls, tenant_id: str, settings: AdapterSettings) -> AdServerConnection:
        """*tenant_id*'s connection for *settings* that are not saved, such as those a connection test tries.

        The settings ride an in-memory record, never added to a session, through :meth:`_of`.
        """
        return cls._of(tenant_id, unsaved_record(tenant_id, adapter_id_of(settings), settings))

    def adapter(self, identity: PublicIdentity, *, sandbox: bool | None = None) -> Adapter:
        """The adapter of this connection, acting for *identity*: a buyer, or the seller itself.

        *sandbox* is the account the work is on, when that is a stored buy's own
        (:class:`BuyAdapters`); otherwise the request's account decides.
        """
        return _build(identity, self._config, sandbox=identity.in_sandbox if sandbox is None else sandbox)

    def seller_adapter(self) -> Adapter:
        """The adapter of this connection acting for the seller itself, for work no buyer asked for.

        Inventory and orders sync, the advertiser list, the reporting jobs and the connection test
        act for no buyer, so the adapter refuses an operation that needs a buyer's registration.
        """
        from src.core.resolved_identity import seller_identity

        return self.adapter(seller_identity(self._config.tenant_id))

    @property
    def adapter_id(self) -> str:
        """The id of the connection's adapter, its module's ``ID``: what the record names."""
        return self._config.adapter_type

    @property
    def settings(self) -> AdapterSettings:
        """The connection's settings, read with its adapter's ``Settings``: what readiness asks.

        Raises:
            UnreadableSettingsError: The settings do not validate.
        """
        return stored_settings(self._config)

    @property
    def configured(self) -> bool:
        """Whether the connection's ad server is configured: its settings' own answer (``is_configured``).

        Raises:
            UnreadableSettingsError: The settings do not validate.
        """
        return self.settings.is_configured()

    def settings_of[S: AdapterSettings](self, module: AdapterModule[S]) -> S:
        """The connection's settings as *module*'s, for that ad server's own operator work.

        The work an adapter does not yet offer as an operation (GAM's orders sync, reporting,
        targeting values, connection test) reads its settings here. A tenant on another ad server is
        refused as an operation that ad server doesn't offer is; only writing one ad server's
        settings to another's record says to choose it first (:func:`settings_for_edit`).

        Raises:
            AdServerOperationUnsupported: The connection is another adapter's.
            UnreadableSettingsError: The settings do not validate.
        """
        if not _names(self._config, module):
            raise AdServerOperationUnsupported(
                f"Tenant {self.key}'s ad server is {self._config.adapter_type!r}, not {module.ID!r}"
            )
        return _settings_of(module, self._config)


def seller_connections(tenant_id: str) -> tuple[AdServerConnection, ...]:
    """ALL of the seller's ad-server connections: what a seller-wide answer reads, and seller work runs on.

    A seller-wide answer is a union over them; work on a product or a buy reaches its connection
    through the product (:func:`get_adapter`, :class:`BuyAdapters`), never through this. Reads
    the records detached, in a session of their own, so call it before opening a unit of work.
    Nothing catches the refusal to answer in the seller's place.

    A seller has one connection, its ``adapter_config`` record, until #2890 reads them all here.

    Raises:
        TenantNotConfiguredError: The seller has no connection, or one is refused (:meth:`AdServerConnection._of`).
    """
    return (AdServerConnection._of(tenant_id, read_adapter_config(tenant_id)),)


def configured_connections(tenant_id: str) -> tuple[AdServerConnection, ...]:
    """The seller's configured connections: what operator work that reaches the ad server runs on.

    Each connection's adapter decides it (``settings.is_configured``), whichever adapter it is.

    Raises:
        TenantNotConfiguredError: As :func:`seller_connections`, and when settings do not validate.
        AdServerNotConfigured: None of the seller's connections is configured.
    """
    return _configured(tenant_id, seller_connections(tenant_id))


def _configured(tenant_id: str, connections: tuple[AdServerConnection, ...]) -> tuple[AdServerConnection, ...]:
    configured = tuple(connection for connection in connections if connection.configured)
    if not configured:
        raise AdServerNotConfigured(f"Tenant {tenant_id}'s ad server is not configured")
    return configured


def route_connection(tenant_id: str) -> AdServerConnection:
    """The configured connection an operator route acts on: a route that reaches the ad server, or
    shows what only a configured one has (the sync routes, the GAM pages).

    Raises:
        TenantNotConfiguredError, AdCPInternalError: As :func:`stored_connection`.
        AdServerNotConfigured: The connection is not configured.
    """
    (connection,) = _configured(tenant_id, (stored_connection(tenant_id),))
    return connection


def route_answers(tenant_id: str) -> bool:
    """Whether :func:`route_connection` answers the seller's connection rather than refusing it.

    A page shows its link to a route that asks :func:`route_connection` on this answer (the
    dashboard's Reports link), so the link is shown exactly when that route answers.

    Raises:
        AdCPInternalError: As :func:`route_connection`.
    """
    try:
        route_connection(tenant_id)
    except (TenantNotConfiguredError, AdServerNotConfigured):
        return False
    return True


def stored_connection(tenant_id: str) -> AdServerConnection:
    """The connection whose stored settings a setup route reads, configured or not.

    Only for a route that shows or edits what the operator stored before setup is finished: the
    GAM connection test and the stored refresh token it falls back to, the service-account email,
    the tenant API's settings summary, and the product forms the ad server chooses. A route that
    reaches the ad server, or shows what only a configured one has, asks :func:`route_connection`.

    It never picks one of several. A seller with more than one connection is an invariant this
    code does not hold yet, raised as INTERNAL_ERROR, as :meth:`StoredBuys.one` treats a second group.

    CEILING(#2890): a seller has one connection, so the route acts on it; with connections the
    route names its connection, and this and :func:`route_connection` go.

    Raises:
        TenantNotConfiguredError: As :func:`seller_connections`.
        AdCPInternalError: The seller has more than one connection.
    """
    connections = seller_connections(tenant_id)
    if len(connections) > 1:
        raise AdCPInternalError(
            internal_detail=RuntimeError(f"tenant {tenant_id} has {len(connections)} connections before #2890")
        )
    (connection,) = connections
    return connection


def registered_adapter_ids() -> frozenset[str]:
    """The adapter ids the registry holds: a record naming another is one the factory refuses.

    For a query that sorts records before the factory reads them (the admin index's
    configured filter), and for the settings page's ad-server chooser, which shows each one's
    own card; only :func:`_module` turns a stored id into an adapter.
    """
    return frozenset(ADAPTERS)


def registered_posted_names() -> tuple[str, ...]:
    """Every name a registered adapter's settings are posted under (its ``Settings.POSTED_NAMES``), in registry order.

    For a page or API that takes the posted settings of whichever ad server a tenant runs; the
    tenant's own ``Settings`` then refuse a name of another ad server (``posted_settings``).
    """
    return tuple(dict.fromkeys(name for module in ADAPTERS.values() for name in module.Settings.POSTED_NAMES))


def registered_named_settings() -> tuple[str, ...]:
    """Every setting a registered adapter's operator pages post under its own name (``Settings.POSTED_AS_NAMED``), in registry order.

    For a page that takes the posted settings of whichever ad server a tenant runs, beside
    :func:`registered_posted_names`; the tenant's own ``Settings`` refuse a setting of another ad server.
    """
    return tuple(dict.fromkeys(name for module in ADAPTERS.values() for name in module.Settings.POSTED_AS_NAMED))


def registered_names_of(setting: str) -> frozenset[str]:
    """Every name a registered adapter takes *setting* under: its own, and each ``POSTED_NAMES`` name for it.

    For a page that must know whether a request posted *setting* under any name, such as a form
    whose unticked box is absent.
    """
    return frozenset(
        {setting}
        | {
            name
            for module in ADAPTERS.values()
            for name, posted_setting in module.Settings.POSTED_NAMES.items()
            if posted_setting == setting
        }
    )


def seller_refusal(error: TenantNotConfiguredError | OperatorRefusal) -> OperatorRefusal:
    """How an operator page or a job names a seller the factory refuses: the refusal's operator face.

    One per state: no record, ``AdServerNotChosen``; a record naming an ad server the registry
    doesn't hold, ``AdServerNotAvailable``; stored settings that do not validate, an ad server
    not configured, ``AdServerNotConfigured``. A refusal that is an operator's already
    (``AdServerNotConfigured``, ``AnotherAdServerChosen``) stays itself, so an edge catches
    :data:`SELLER_REFUSALS` and maps them all here. A tool answers the factory's refusals as
    CONFIGURATION_ERROR, through *error*.
    """
    if isinstance(error, OperatorRefusal):
        return error
    refusal = error.OPERATOR(f"Tenant {error.tenant_id}: {type(error).__name__}")
    refusal.__cause__ = error
    return refusal


@dataclass(frozen=True)
class ServingSeller:
    """An active seller whose ad server resolved, with its connection and whether it is configured."""

    tenant_id: str
    tenant_name: str
    connection: AdServerConnection
    configured: bool


@dataclass(frozen=True)
class RefusedSeller:
    """A seller the factory refuses, as a page or a job reports it, its code and line computed once.

    Named by its operator refusal (:func:`seller_refusal`): ``code`` is the refusal's class name,
    one vocabulary for every state, and ``message`` its text. A page shows ``message`` where the
    seller's answer would be; a job records ``code``.
    """

    tenant_id: str
    tenant_name: str
    code: str
    message: str

    @classmethod
    def of(cls, tenant_id: str, tenant_name: str, error: TenantNotConfiguredError) -> RefusedSeller:
        refusal = seller_refusal(error)
        return cls(tenant_id, tenant_name, type(refusal).__name__, refusal.MESSAGE)


@dataclass(frozen=True)
class Sellers:
    """Many sellers' ad servers: those a job or page works with, and those it reports as refused.

    A refused seller has no connection, so nothing can build an adapter for it, and no caller tests
    what kind of answer it holds.
    """

    serving: tuple[ServingSeller, ...]
    refused: tuple[RefusedSeller, ...]

    @cached_property
    def _serving_by_tenant(self) -> dict[str, ServingSeller]:
        return {seller.tenant_id: seller for seller in self.serving}

    @cached_property
    def _refused_by_tenant(self) -> dict[str, RefusedSeller]:
        return {seller.tenant_id: seller for seller in self.refused}

    @cached_property
    def connections(self) -> dict[str, tuple[AdServerConnection, ...]]:
        """Each serving seller's connections, from the records listed, by tenant id: what the setup checklist takes."""
        return {seller.tenant_id: (seller.connection,) for seller in self.serving}

    def serving_of(self, tenant_id: str) -> ServingSeller | None:
        """*tenant_id*'s serving seller, or None when it is refused or not listed."""
        return self._serving_by_tenant.get(tenant_id)

    def refusal_of(self, tenant_id: str) -> RefusedSeller | None:
        """*tenant_id*'s refusal, or None when it serves or is not listed."""
        return self._refused_by_tenant.get(tenant_id)

    def log_refused(self, job: str) -> None:
        """Log each refused seller for *job*, which goes on with the others: one line, at WARNING."""
        for seller in self.refused:
            logger.warning("%s: seller %s (%s) refused: %s", job, seller.tenant_id, seller.tenant_name, seller.code)


def seller_ad_servers(tenants: Iterable[Tenant]) -> Sellers:
    """Each seller's ad-server connection, or its refusal: the one read of many sellers' records.

    *tenants* are the tenant rows the caller already read, each with its ``adapter_config``
    record loaded (or loadable on the caller's open session); this reads the record, so no caller
    does. A seller with no record, a record naming an ad server the registry doesn't hold, or
    settings that do not validate is refused for itself alone, and the others are still read: the
    refusal is reported where the seller appears, and nothing answers in its place.
    """
    serving: list[ServingSeller] = []
    refused: list[RefusedSeller] = []
    for tenant in tenants:
        tenant_id, tenant_name, config = tenant.tenant_id, tenant.name, tenant.adapter_config
        try:
            connection = AdServerConnection._of(tenant_id, config)
            configured = connection.configured
        except TenantNotConfiguredError as error:
            refused.append(RefusedSeller.of(tenant_id, tenant_name, error))
        else:
            serving.append(ServingSeller(tenant_id, tenant_name, connection, configured))
    return Sellers(serving=tuple(serving), refused=tuple(refused))


def seller_ad_servers_doing(work: Callable[[AdapterCapabilities], bool]) -> Sellers:
    """Every active seller whose ad server does *work* and is configured, and every one refused.

    The one tenant selection of the jobs across sellers (the scheduled inventory sync, the
    format metrics, the simulator restart, the sync API's tenant lists): an active seller whose
    adapter's capabilities answer *work*, and whose settings are configured (``is_configured``). A
    seller whose ad server cannot be resolved is in ``refused``, so the job reports it and goes on.
    Each connection is built from the record listed, read in one short session that closes before
    the job writes anything.
    """
    sellers = seller_ad_servers(read_active_sellers())
    return Sellers(
        serving=tuple(
            seller
            for seller in sellers.serving
            if seller.configured and work(seller.connection.adapter_class.capabilities)
        ),
        refused=sellers.refused,
    )


def inventory_syncing_sellers() -> Sellers:
    """Every active seller whose configured ad server syncs inventory, and every one refused: the
    sellers the sync API lists and the scheduled sync runs, named once."""
    return seller_ad_servers_doing(lambda capabilities: capabilities.supports_inventory_sync)


def connections_configured(connections: Iterable[AdServerConnection]) -> bool:
    """Whether every one of a seller's *connections* is configured: THE readiness rule.

    The setup gate asks it through :func:`seller_configured`, and the setup checklist of the
    connections it already holds (``Sellers.connections``).

    Raises:
        UnreadableSettingsError: A connection's settings do not validate.
    """
    return all(connection.configured for connection in connections)


def seller_configured(tenant_id: str) -> bool:
    """Whether every ad-server connection of the seller is configured: the seller-wide readiness answer.

    Raises:
        TenantNotConfiguredError: As :func:`seller_connections`, and when settings do not validate.
    """
    return connections_configured(seller_connections(tenant_id))


def seller_inventory_sync(tenant_id: str) -> InventorySync:
    """The seller's inventory and orders sync (``adapter.inventory_sync``), on its configured connection.

    A sync route answers the one job it started, on the connection the route acts on
    (:func:`route_connection`). The sync acts for no buyer (:meth:`AdServerConnection.seller_adapter`).

    Raises:
        TenantNotConfiguredError, AdServerNotConfigured, AdCPInternalError: As :func:`route_connection`.
        AdServerOperationUnsupported: The seller's ad server syncs no inventory.
    """
    return route_connection(tenant_id).seller_adapter().inventory_sync


@dataclass(frozen=True)
class BuyGroup:
    """Stored buys whose products got one adapter, for one caller: the work on them shares it.

    ``key`` names the connection the adapter is on (:func:`_key`). ``identity`` is the caller the
    adapter acts for, and ``media_buy_ids`` the buys, in the order they were asked for.
    """

    key: ConnectionKey
    identity: ResolvedIdentity
    adapter: Adapter
    media_buy_ids: tuple[str, ...]


class UnreachedCause(StrEnum):
    """Why no adapter reaches a stored buy."""

    #: The seller no longer holds any product the buy's packages book (until #2483 archives
    #: products instead of deleting them).
    NO_PRODUCT_HELD = "no_product_held"


@dataclass(frozen=True)
class UnreachedBuy:
    """A stored buy no adapter reaches, and why: a defect in the seller's store the buyer cannot repair."""

    media_buy_id: str
    cause: UnreachedCause


@dataclass(frozen=True)
class StoredBuys:
    """What :class:`BuyAdapters` answers: the groups of work, and the buys no adapter reaches.

    The factory builds no response. A caller decides what an unreached buy means for it: a
    single-buy flow refuses it (:meth:`one`), a delivery read reports it with zero metrics and a
    snapshot read answers ``SNAPSHOT_UNSUPPORTED`` for it, each with the advisory for seller-owned
    stored state.
    """

    groups: tuple[BuyGroup, ...]
    unreached: tuple[UnreachedBuy, ...] = ()
    #: The stored buys asked for, in request order; none for a buy being created.
    requested: tuple[str, ...] = ()

    def one(self) -> BuyGroup:
        """The one group of work on the single buy asked for, stored or being created.

        For update, approval, the push, create and the operations page, which run one flow with
        one adapter. A stored buy in no group reaches no ad server (its products are gone, or the
        buy has no row), and is refused here, once, for every single-buy flow. A buy being created
        always has its products, so its group is always there.

        Raises:
            AdCPPersistedStateError: CONFIGURATION_ERROR, terminal: the buy reaches no ad server.
            AdCPInternalError: The buy reached more than one ad-server connection (the ceiling below).

        CEILING: one group per buy. RFC #2529 §6 fixes the order: "Step 3 (#2483) groups a buy's
        packages by the connection key of their products' adapters" and lands before the
        connections (#2890). Until #2890 changes :func:`_key`, every product of a tenant-scoped
        load has the tenant's key, and #2483 rewrites update, approval and create to plan and
        execute per connection before #2890 can make a second key. So a second group is an
        invariant violated in this code, not a request to refuse: the owner replaced the
        cross-connection refusal with booking, so a second group is this seller's own fault, never
        a buyer's: it is raised as INTERNAL_ERROR, and the first group is never taken silently.
        """
        media_buy_id = self.requested[0] if self.requested else None
        groups = self.groups
        if len(groups) > 1:
            raise AdCPInternalError(
                details=EntityRefDetails(media_buy_id=media_buy_id),
                internal_detail=RuntimeError(
                    f"a single buy reached {len(groups)} ad-server connections before #2483 books across them"
                ),
            )
        if not groups:
            raise AdCPPersistedStateError(details=ConfigurationDetails(media_buy_id=media_buy_id))
        return groups[0]


class BuyAdapters:
    """The adapters of buys' products: the one entry point for work on a buy.

    A buy has no adapter of its own. Its packages book products, each product gets its adapter
    from :func:`get_adapter`, and :func:`_grouped` groups the buys by the adapter they got (the
    product's connection key, and whether the work is on a sandbox account). One identity per call:

    :meth:`of` takes the stored buy rows the caller read and :meth:`for_products` the products of a
    buy being created, on the caller's open unit of work, whose session loads the packages, the
    products and the record each is read through (#1644, #2647). The adapters outlive the unit: an
    adapter holds no session.

    The identity is the caller's. A buyer's request has its own. Work on a stored buy with no
    request (the approval, the push after a creative's approval) acts as the buy's owner, resolved
    once where the work starts from the buy's id (:meth:`as_owner`). A flow on one stored buy for a
    request asks :meth:`stored`.
    """

    def __init__(self, identity: ResolvedIdentity, uow: MediaBuyUoW | AdminCreativeUoW):
        assert uow.media_buys is not None and uow.products is not None, "BuyAdapters needs an open unit of work"
        self._identity = identity
        self._uow = uow

    @classmethod
    def stored(cls, identity: ResolvedIdentity, media_buy_id: str) -> BuyGroup:
        """The one group of work on the stored buy *media_buy_id*, acting for *identity*.

        The entry for a flow on one stored buy that a request started. It reads the buy in a unit
        of its own, so call it with none open, after the identity was resolved with none open
        (#1644). The adapter outlives the unit.

        Raises:
            AdCPPersistedStateError: CONFIGURATION_ERROR, terminal: the buy reaches no ad server
                (:meth:`StoredBuys.one`).
            AdCPInternalError: The buy reached more than one ad-server connection.
            AdCPConfigurationError: Its connection's adapter cannot be built.
        """
        # Call-time import: tests patch src.core.database.repositories.MediaBuyUoW.
        from src.core.database.repositories import MediaBuyUoW

        with MediaBuyUoW(identity.tenant_id) as uow:
            assert uow.media_buys is not None
            return cls(identity, uow).of(uow.media_buys.get_by_ids([media_buy_id])).one()

    @classmethod
    def as_owner(cls, tenant_id: str, media_buy_id: str) -> BuyGroup:
        """The one group of work on the stored buy *media_buy_id*, acting for its owner on its account.

        For work on a stored buy that no request started (the approval, the push after a
        creative's approval). The caller names the buy and reads nothing: the owner is read and
        resolved once (:func:`~src.core.resolved_identity.identity_of`), and the buy grouped in a
        unit that opens after that one closed, so call it with none open (#1644).

        Raises:
            As :meth:`stored` and :func:`~src.core.resolved_identity.identity_of`.
        """
        from src.core.resolved_identity import identity_of

        return cls.stored(identity_of(tenant_id, media_buy_id), media_buy_id)

    def of(self, buys: Sequence[MediaBuy]) -> StoredBuys:
        """The stored *buys*, grouped by the products their packages book, acting for this caller.

        The rows are the caller's, read on this unit of work, whose session loads the packages
        (``MediaBuy.packages``; a read of many buys loads them with the buys) and the products
        they book, in one read. A buy whose products the seller no longer holds is answered as
        unreached, so work over many buys goes on for the others. An adapter the seller cannot
        build refuses the whole work; #2895 answers a snapshot read per package instead.

        Raises:
            AdCPConfigurationError: A connection's adapter cannot be built.
        """
        from src.core.database.repositories.media_buy import stored_package_of

        assert self._uow.products is not None
        product_ids_of = {
            buy.media_buy_id: sorted(
                {product_id for package in buy.packages if (product_id := stored_package_of(package).product_id)}
            )
            for buy in buys
        }
        held = {
            product.product_id: product
            for product in self._uow.products.list_by_ids(
                sorted({pid for ids in product_ids_of.values() for pid in ids})
            )
        }
        # A stored buy's own account decides sandbox, whatever account the request names: a read
        # naming none reaches buys on every account (sandbox.mdx 3.2.7 :11 "Sandbox is
        # account-level, not per-request").
        sandbox_of = {buy.media_buy_id: bool(buy.account.sandbox) for buy in buys}
        rows: list[tuple[str | None, Product, bool]] = []
        unreached: list[UnreachedBuy] = []
        for media_buy_id, product_ids in product_ids_of.items():
            products = [held[product_id] for product_id in product_ids if product_id in held]
            if not products:
                unreached.append(UnreachedBuy(media_buy_id, UnreachedCause.NO_PRODUCT_HELD))
                continue
            rows.extend((media_buy_id, product, sandbox_of[media_buy_id]) for product in products)
        return StoredBuys(
            groups=_grouped(self._identity, rows), unreached=tuple(unreached), requested=tuple(product_ids_of)
        )

    def for_products(self, products: Sequence[Product]) -> StoredBuys:
        """The groups of the products a buy being created names, acting for the request's caller.

        Raises:
            AdCPConfigurationError: A connection's adapter cannot be built.
        """
        sandbox = self._identity.in_sandbox
        return StoredBuys(groups=_grouped(self._identity, ((None, product, sandbox) for product in products)))


def _grouped(identity: ResolvedIdentity, rows: Iterable[tuple[str | None, Product, bool]]) -> tuple[BuyGroup, ...]:
    """Group (media_buy_id, product, sandbox) rows by the adapter each product gets, acting for *identity*.

    Each product's adapter is :func:`get_adapter`'s, decided by the product's connection key and
    the sandbox the work is on, so the rows are grouped by that pair, and :func:`get_adapter` is
    asked once per group: a read over many buys on one connection builds one ad-server client. Buys
    on a sandbox account and on a live one under one key are two groups: the simulator answers the
    first, the ad server the second. A buy whose products span keys lands in each key's group
    (#2483 books it across them). A row with no buy id (a buy being created) adds no id.
    """
    adapters: dict[tuple[ConnectionKey, bool], Adapter] = {}
    buys: dict[tuple[ConnectionKey, bool], dict[str, None]] = {}
    for media_buy_id, product, sandbox in rows:
        group = (_key(product), sandbox)
        if group not in adapters:
            adapters[group] = get_adapter(identity, product, sandbox=sandbox)
            buys[group] = {}
        if media_buy_id is not None:
            buys[group][media_buy_id] = None
    return tuple(
        BuyGroup(key=key, identity=identity, adapter=adapter, media_buy_ids=tuple(buys[key, sandbox]))
        for (key, sandbox), adapter in adapters.items()
    )


def _key(product: Product) -> ConnectionKey:
    """The connection *product* sits on: its tenant until #2890 gives products a connection."""
    return ConnectionKey(product.tenant_id)


def _build(identity: PublicIdentity, config: AdapterConfig, *, sandbox: bool) -> Adapter:
    """The one constructor: the adapter *config* names, acting for *identity*.

    THE ACCOUNT DECIDES FIRST. Work on a SANDBOX account (*sandbox*) is answered by the simulating
    adapter whatever ad server the record names, and the short-circuit sits above every
    adapter's construction, so a sandbox account cannot reach a live ad server by construction.
    The account is a stored buy's own for work on it, and the request's for a buy being created
    and for seller-wide work (:meth:`AdServerConnection.adapter`).
    Pinned AdCP ``docs/media-buy/advanced-topics/sandbox.mdx`` (3.2.7):

    * :11 "Sandbox is account-level, not per-request. Once a request references a sandbox
      account, the entire request is treated as sandbox."
    * :232 "MUST NOT make real ad platform API calls (no real orders, line items, etc.)".
    * :235 "MUST return realistic response shapes with simulated data", which is why this
      ROUTES rather than refuses.

    ``accounts.sandbox`` is the ONLY input, per :224 "Sandbox mode is determined solely by the
    account reference", and per critical pattern #11.

    The simulator runs under the mock's own settings when the record names the mock, and the
    mock's defaults otherwise. It stands in for the ad server the record names, so it carries
    that ad server's one creative fact: when it takes creatives onto booked orders (GAM), the
    simulator does too, and the push, the approval's upload and the hold reach the simulator.

    Raises:
        AdCPConfigurationError: The record's settings do not validate.
    """
    module = _module(config)
    if sandbox:
        logger.info(
            "[ADAPTER_SELECT] the work is on a sandbox account: answering with the simulating "
            "adapter instead of the tenant's configured %r",
            config.adapter_type,
        )
        simulated = _settings_of(mock, config) if module is mock else mock.Settings()
        traffics = module.Adapter.capabilities.supports_creative_trafficking
        return _instantiate(mock.Adapter, simulated.model_copy(update={"traffics_creatives": traffics}), identity)
    return _instantiate(module.Adapter, _settings_of(module, config), identity)


def _instantiate(adapter_class: type[Adapter], settings: AdapterSettings, identity: PublicIdentity) -> Adapter:
    """Construct *adapter_class*: the one line that calls an adapter's constructor.

    Everything above it (the record read, the sandbox decision, the settings read and every
    refusal) runs in every test; an in-process test stands in for the ad server here and
    nowhere else (``tests/harness/_mixins.py``, ``stand_in_builders``).
    """
    return adapter_class(settings, identity)


def _module(config: AdapterConfig) -> AdapterModule[Any]:
    """The adapter module *config* names (:func:`_module_named`)."""
    return _module_named(config.tenant_id, config.adapter_type)


def _module_named(tenant_id: str, adapter_id: str) -> AdapterModule[Any]:
    """The adapter module *adapter_id* names: the one place an id becomes an adapter.

    A stored id and one an operator chooses for *tenant_id* are both plain strings, which nothing
    else checks against the registered adapters.

    Raises:
        UnknownAdServerError: *adapter_id* names no registered adapter (a TenantNotConfiguredError).
    """
    module = ADAPTERS.get(adapter_id)
    if module is None:
        raise UnknownAdServerError(tenant_id)
    return module


def stored_settings(config: AdapterConfig) -> AdapterSettings:
    """The settings *config* holds, read with the module the record names.

    For work that changes a setting every adapter has (manual approval) and for a readiness
    question every adapter answers (``is_configured``, ``supported_currencies``), without naming
    the adapter.

    Raises:
        TenantNotConfiguredError: The record names no registered adapter.
        AdCPConfigurationError: The settings do not validate.
    """
    return _settings_of(_module(config), config)


def default_settings(tenant_id: str, adapter_id: str) -> AdapterSettings:
    """The defaults of the ad server *adapter_id* names, for a tenant that has no record yet.

    Nothing is read or locked: a tenant being created has no record to edit.

    Raises:
        UnknownAdServerError: *adapter_id* names no registered adapter.
    """
    return _module_named(tenant_id, adapter_id).Settings()


#: Each registered adapter's id, by its ``Settings`` class.
_ID_BY_SETTINGS: dict[type[AdapterSettings], str] = {module.Settings: module.ID for module in ADAPTERS.values()}


def adapter_id_of(settings: AdapterSettings) -> str:
    """The id of the adapter whose ``Settings`` *settings* are.

    Raises:
        AdCPInternalError: *settings* are no registered adapter's ``Settings``: a caller built them
            from another class.
    """
    try:
        return _ID_BY_SETTINGS[type(settings)]
    except KeyError as exc:
        raise AdCPInternalError(internal_detail=exc) from exc


def store_settings(adapter_configs: AdapterConfigRepository, settings: AdapterSettings) -> None:
    """Store *settings* as the tenant's: the one write of an adapter's settings. The caller commits.

    *adapter_configs* is the tenant's repository, from the caller's unit of work. The record names
    the adapter whose ``Settings`` these are, so its id and its document cannot disagree. A tenant
    with no record gets one, and one that named another adapter now names this.
    """
    adapter_configs.save(adapter_id_of(settings), settings)


@overload
def settings_for_edit(adapter_configs: AdapterConfigRepository, *, replace: bool = False) -> AdapterSettings: ...
@overload
def settings_for_edit[SettingsT: AdapterSettings](
    adapter_configs: AdapterConfigRepository, module: AdapterModule[SettingsT], *, replace: bool = False
) -> SettingsT: ...
@overload
def settings_for_edit(
    adapter_configs: AdapterConfigRepository, *, chosen: str, replace: bool = False
) -> AdapterSettings: ...
def settings_for_edit(
    adapter_configs: AdapterConfigRepository,
    module: AdapterModule[Any] | None = None,
    *,
    chosen: str | None = None,
    replace: bool = False,
) -> AdapterSettings:
    """The tenant's settings, to change and give back to :func:`store_settings`.

    Read when called, with the record locked until the unit's transaction ends, so a change another
    operator commits meanwhile is waited for and kept. Hold it for the change alone: no call to
    another system belongs between this and the commit.

    * With neither *module* nor *chosen*: the settings of the ad server the tenant runs.
    * With *module*, for that ad server's own code: the tenant's settings for it, or its defaults
      when the tenant has no record.
    * With *chosen*, the id of the ad server an operator chose: the tenant's settings when it
      already runs that one, and its defaults otherwise. Settings belong to the adapter that
      declares them, so a tenant that changes its ad server starts afresh.
    * With *replace*, the defaults of the ad server the case names, whatever the record holds: an
      operator's deliberate replacement of stored settings, the one way to repair a document that
      does not validate (``UnreadableSettingsError``).

    Raises:
        TenantNotConfiguredError: The tenant has no record, and neither *module* nor *chosen* is given.
        UnknownAdServerError: *chosen*, or the tenant's record, names no registered adapter.
        AnotherAdServerChosen: The tenant's record names another adapter than *module*.
        AdCPConfigurationError: The stored settings do not validate.
    """
    tenant_id = adapter_configs.tenant_id
    if chosen is not None:
        module = _module_named(tenant_id, chosen)
    record = adapter_configs.find_for_update()
    if module is None:
        connection = AdServerConnection._of(tenant_id, record)
        return _module(connection._config).Settings() if replace else connection.settings
    if record is None or replace or (chosen is not None and not _names(record, module)):
        return module.Settings()
    return _settings_of(module, record)


@overload
def edited_settings[SettingsT: AdapterSettings](
    adapter_configs: AdapterConfigRepository, module: AdapterModule[SettingsT]
) -> AbstractContextManager[SettingsT]: ...
@overload
def edited_settings(adapter_configs: AdapterConfigRepository) -> AbstractContextManager[AdapterSettings]: ...
def edited_settings(
    adapter_configs: AdapterConfigRepository, module: AdapterModule[Any] | None = None
) -> AbstractContextManager[AdapterSettings]:
    """The tenant's settings, to change by assignment in a ``with`` block. The caller commits.

    Read, and the record locked, when the block is entered (:func:`settings_for_edit`, whose
    refusals it raises), then stored (:func:`store_settings`) when the block exits cleanly. A
    block that raises stores nothing.
    """
    return _edited(adapter_configs, module)


@contextmanager
def _edited(adapter_configs: AdapterConfigRepository, module: AdapterModule[Any] | None) -> Iterator[AdapterSettings]:
    settings = settings_for_edit(adapter_configs) if module is None else settings_for_edit(adapter_configs, module)
    yield settings
    store_settings(adapter_configs, settings)


def _settings_of[SettingsT: AdapterSettings](module: AdapterModule[SettingsT], config: AdapterConfig) -> SettingsT:
    """The settings *config* holds for *module*: the one read of an adapter's settings.

    Private to the factory: it reads a record's settings with the module's ``Settings`` before it
    builds the adapter and for a settings edit, and code outside reads a connection's settings
    through :meth:`AdServerConnection.settings_of` or :attr:`AdServerConnection.settings`. Its refusal of
    another adapter's record is the settings write's (:func:`settings_for_edit`).

    Raises:
        UnknownAdServerError: *config* names no registered adapter, refused before it is compared.
        AnotherAdServerChosen: *config* names another adapter.
        UnreadableSettingsError: The settings do not validate with the module's ``Settings``; for
            that tenant alone.
    """
    from pydantic import ValidationError

    recorded = _module(config)
    if not _names(config, module):
        raise AnotherAdServerChosen(f"Tenant {config.tenant_id}'s ad server is {recorded.ID!r}, not {module.ID!r}")
    try:
        return module.Settings.model_validate(config.config_json)
    except ValidationError as exc:
        raise UnreadableSettingsError(config.tenant_id, internal_detail=exc) from exc


def _names(config: AdapterConfig, module: AdapterModule[Any]) -> bool:
    """Whether *config* is a record of *module*'s ad server: the one comparison of a record with a module."""
    return config.adapter_type == module.ID
