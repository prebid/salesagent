"""The one factory that builds every ad-server adapter (#2523, RFC #2529 §3).

Core reaches an ad server two ways, and both end in :func:`_build`:

* **Through a product.** :func:`get_adapter` builds the adapter that serves a product, acting for
  a buyer. :class:`BuyAdapters` groups buys, stored or being created, by the connection key of
  their products' adapters (:class:`BuyGroup`).
* **Through an account.** :func:`seller_ad_server` answers the seller's ad-server account for work
  that has no product: a seller-wide answer reads the account's adapter class.

The ``adapter_config`` record is the one source for which ad server a tenant uses; the legacy
``ad_server`` column of ``tenants`` is not mapped. Asking for the seller's ad server returns it or
raises ``TenantNotConfiguredError`` (``CONFIGURATION_ERROR``): for a tenant with no record and for
a record naming no adapter id alike. There is no fallback to the mock adapter.

Each adapter sits on one account, named by a :data:`ConnectionKey`. The key is the tenant until
the connections land (#2890); then it is the product's connection, and only :func:`_key` and the
relationship :func:`get_adapter` reads change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NewType, overload

from src.adapters import ADAPTERS, mock
from src.adapters.base import AdapterCapabilities, AdapterModule, AdapterSettings, AdServerAdapter
from src.core.errors.details import ConfigurationDetails, EntityRefDetails
from src.core.exceptions import (
    AdCPConfigurationError,
    AdCPInternalError,
    AdCPPersistedStateError,
    AdCPSalesAgentError,
)

if TYPE_CHECKING:
    from src.core.database.models import AdapterConfig, MediaBuy, Product
    from src.core.database.repositories.uow import AdminCreativeUoW, MediaBuyUoW
    from src.core.operator_errors import OperatorRefusal
    from src.core.resolved_identity import PublicIdentity, ResolvedIdentity

logger = logging.getLogger(__name__)

ConnectionKey = NewType("ConnectionKey", str)
"""Names the ad-server account an adapter talks to: the tenant id until #2890, then the connection."""

Adapter = AdServerAdapter[Any]
"""An adapter the factory built; which one is the record's business, never the caller's."""


def get_adapter(identity: ResolvedIdentity, product: Product) -> Adapter:
    """The adapter that serves *product*, acting for *identity*.

    Reads the product's ad-server record through the product's own relationships, on the session
    the product was loaded on, so it opens no session of its own: a caller holding a unit of work
    loads the product through that unit and calls this while the unit is open (#1644, #2647).

    Raises:
        TenantNotConfiguredError: The tenant has no ``adapter_config`` record, or the record names
            no adapter id.
    """
    return _build(identity, product.tenant.adapter_config)


@dataclass(frozen=True)
class AdServerAccount:
    """One ad-server account of the seller, for work that has no product.

    ``adapter_class`` answers the class-level facts (capabilities, creative formats, default
    channels and delivery measurement); :meth:`adapter` builds the adapter for a caller.
    """

    key: ConnectionKey
    adapter_class: type[Adapter]
    _config: AdapterConfig

    @classmethod
    def of(cls, tenant_id: str, config: AdapterConfig | None) -> AdServerAccount:
        """*tenant_id*'s account, from the record *config* a caller already read.

        Raises:
            TenantNotConfiguredError: *config* is ``None``, or names no registered adapter.
        """
        if config is None:
            from src.core.database.repositories.adapter_config import TenantNotConfiguredError

            raise TenantNotConfiguredError(tenant_id)
        return cls(key=ConnectionKey(tenant_id), adapter_class=_module(config).Adapter, _config=config)

    def adapter(self, identity: PublicIdentity) -> Adapter:
        """The adapter of this account, acting for *identity*: a buyer, or the seller itself.

        Work that acts for no buyer (inventory and orders sync, the advertiser list, the
        reporting jobs) passes ``seller_identity(tenant_id)``; its adapter refuses an
        operation that needs a buyer's registration.
        """
        return _build(identity, self._config)

    @property
    def settings(self) -> AdapterSettings:
        """The account's settings, read with its adapter's ``Settings``: what readiness asks.

        Raises:
            AdCPConfigurationError: The settings do not validate.
        """
        return stored_settings(self._config)


def seller_ad_server(tenant_id: str) -> AdServerAccount:
    """The seller's ad-server account, for work that has no product.

    Reads the record detached, in a session of its own, so call it before opening a unit of work.
    A caller with an answer of its own for a seller with no ad server catches the refusal.

    CEILING(#2890): one account per seller. Until connections land every product of the tenant
    sits on this account (:func:`_key` is the tenant), so its class answers for each of them;
    with connections a seller-wide answer reads each connection's account.

    Raises:
        TenantNotConfiguredError: The tenant has no ``adapter_config`` record, or the record names
            no adapter id.
    """
    from src.core.database.repositories.adapter_config import read_adapter_config

    return AdServerAccount.of(tenant_id, read_adapter_config(tenant_id))


def registered_adapter_ids() -> frozenset[str]:
    """The adapter ids the registry holds: a record naming another is one the factory refuses.

    For a query that sorts records before the factory reads them (the admin index's
    configured filter); only :func:`_module` turns a stored id into an adapter.
    """
    return frozenset(ADAPTERS)


def for_each_seller[T](
    records: Iterable[tuple[str, AdapterConfig | None]], read: Callable[[AdServerAccount], T]
) -> dict[str, T | AdCPConfigurationError]:
    """*read* of each seller's ad-server account, or that seller's refusal: the one per-seller answer.

    For a page or job over many sellers. *records* are each tenant id with the record the caller
    already read (``None`` when the tenant has none). A seller with no record, a record naming an
    ad server the registry doesn't hold, or settings that do not validate is refused for itself
    alone, and the others are still read: the refusal is reported where the seller appears, and
    nothing answers in its place.
    """
    answers: dict[str, T | AdCPConfigurationError] = {}
    for tenant_id, config in records:
        try:
            answers[tenant_id] = read(AdServerAccount.of(tenant_id, config))
        except AdCPConfigurationError as refusal:
            answers[tenant_id] = refusal
    return answers


def seller_refusal(error: AdCPConfigurationError) -> OperatorRefusal | AdCPConfigurationError:
    """How an operator page or a job names a seller the factory refuses: one refusal per record state.

    No record is ``NoAdapterConfigured``; a record naming an ad server the registry doesn't hold is
    ``AdServerNotAvailable``. Settings that do not validate are a defect, and stay themselves. A
    tool answers all three as CONFIGURATION_ERROR, through *error* itself.
    """
    from src.core.database.repositories.adapter_config import TenantNotConfiguredError, UnknownAdServerError
    from src.core.operator_errors import AdServerNotAvailable, NoAdapterConfigured

    refusal: OperatorRefusal
    if isinstance(error, UnknownAdServerError):
        refusal = AdServerNotAvailable(f"Tenant {error.tenant_id}'s record names an ad server this seller doesn't run")
    elif isinstance(error, TenantNotConfiguredError):
        refusal = NoAdapterConfigured(f"Tenant {error.tenant_id} has no adapter_config record")
    else:
        return error
    refusal.__cause__ = error
    return refusal


def refusal_code(error: AdCPConfigurationError) -> str:
    """The code a job records for a seller the factory refuses (:func:`seller_refusal`)."""
    refusal = seller_refusal(error)
    return refusal.error_code if isinstance(refusal, AdCPConfigurationError) else type(refusal).__name__


@dataclass(frozen=True)
class SellerAdServer:
    """An active seller a cross-tenant job runs over: its ad-server account, or its refusal."""

    tenant_id: str
    tenant_name: str
    answer: AdServerAccount | AdCPConfigurationError


def seller_ad_servers_doing(work: Callable[[AdapterCapabilities], bool]) -> list[SellerAdServer]:
    """Every active seller whose ad server does *work* and is configured, and every one refused.

    The one tenant selection of the jobs across sellers (the scheduled inventory sync, the
    format metrics, the sync API's tenant lists): an active seller whose adapter's capabilities
    answer *work*, and whose settings are configured (``is_configured``). A seller whose ad
    server cannot be resolved is listed with its refusal, so the job records it and goes on.
    Each account is built from the record listed, read in one short session that closes before
    the job writes anything.
    """
    from src.core.database.repositories.adapter_config import read_active_sellers

    rows = read_active_sellers()
    names = {tenant_id: name for tenant_id, name, _config in rows}

    def doing(account: AdServerAccount) -> AdServerAccount | None:
        if work(account.adapter_class.capabilities) and account.settings.is_configured():
            return account
        return None

    answers = for_each_seller(((tenant_id, config) for tenant_id, _name, config in rows), doing)
    return [
        SellerAdServer(tenant_id, names[tenant_id], answer)
        for tenant_id, answer in answers.items()
        if answer is not None
    ]


def configured_ad_server(tenant_id: str) -> AdServerAccount:
    """The seller's ad-server account, configured: for operator work that reaches the ad server.

    The adapter's own answer decides it (``settings.is_configured``), whichever adapter it is.

    Raises:
        NoAdapterConfigured: The tenant has no ad-server record (:func:`seller_refusal`).
        AdServerNotAvailable: Its record names an ad server the registry doesn't hold.
        AdServerNotConfigured: Its ad server is not configured.
        AdCPConfigurationError: The stored settings do not validate.
    """
    from src.core.database.repositories.adapter_config import TenantNotConfiguredError
    from src.core.operator_errors import AdServerNotConfigured

    try:
        account = seller_ad_server(tenant_id)
    except TenantNotConfiguredError as e:
        raise seller_refusal(e) from e
    if not account.settings.is_configured():
        raise AdServerNotConfigured(f"Tenant {tenant_id}'s ad server is not configured")
    return account


@dataclass(frozen=True)
class BuyGroup:
    """Stored buys on one ad-server account, for one owner: the work on them shares one adapter.

    ``key`` names the account (:func:`_key`), ``identity`` the caller the adapter acts for, and
    ``media_buy_ids`` the buys, in the order they were asked for.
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
    #: The buy's owner does not resolve from its row (``identity_of``): its principal is gone, or
    #: its account refuses, for one. Work that acts as the owner cannot act on this buy.
    OWNER_UNRESOLVED = "owner_unresolved"


@dataclass(frozen=True)
class UnreachedBuy:
    """A stored buy no adapter reaches, and why: a defect in the seller's store the buyer cannot repair.

    ``error`` is the refusal that left it unreached, when one was raised: an owner that does not
    resolve carries ``identity_of``'s, which a single-buy flow raises as it is (:meth:`StoredBuys.one`).
    """

    media_buy_id: str
    cause: UnreachedCause
    error: AdCPSalesAgentError | None = None


@dataclass(frozen=True)
class StoredBuys:
    """What :class:`BuyAdapters` answers: the groups of work, and the buys no adapter reaches.

    The factory builds no response. A caller decides what an unreached buy means for it: a
    single-buy flow refuses it (:meth:`one`), a delivery read reports it with zero metrics and a
    snapshot read answers ``SNAPSHOT_UNSUPPORTED`` for it, each with the advisory for seller-owned
    stored state, and the creative hold logs and skips it.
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
            AdCPSalesAgentError: The refusal the buy's owner raised when it did not resolve, as
                it is.
            AdCPPersistedStateError: CONFIGURATION_ERROR, terminal: the buy reaches no ad server.
            AdCPInternalError: The buy reached more than one ad-server account (the ceiling below).

        CEILING: one group per buy. RFC #2529 §6 fixes the order: "Step 3 (#2483) groups a buy's
        packages by the connection key of their products' adapters" and lands before the
        connections (#2890). Until #2890 changes :func:`_key`, every product of a tenant-scoped
        load has the tenant's key, and #2483 rewrites update, approval and create to plan and
        execute per connection before #2890 can make a second key. So a second group is an
        invariant violated in this code, not a request to refuse: the owner replaced the
        cross-account refusal with booking, so a second group is this seller's own fault, never
        a buyer's: it is raised as INTERNAL_ERROR, and the first group is never taken silently.
        """
        media_buy_id = self.requested[0] if self.requested else None
        for unreached in self.unreached:
            if unreached.error is not None:
                raise unreached.error
        groups = self.groups
        if len(groups) > 1:
            raise AdCPInternalError(
                details=EntityRefDetails(media_buy_id=media_buy_id),
                internal_detail=RuntimeError(
                    f"a single buy reached {len(groups)} ad-server accounts before #2483 books across them"
                ),
            )
        if not groups:
            raise AdCPPersistedStateError(details=ConfigurationDetails(media_buy_id=media_buy_id))
        return groups[0]


class BuyAdapters:
    """The adapters of buys' ad-server accounts: the one entry point for work on a buy.

    One identity per call, and one grouping (:func:`_grouped`), which calls :func:`get_adapter`
    for each product a buy books and groups the buys by the product's connection key, building
    one adapter per group:

    * a buyer's request (update, delivery, ``get_media_buys``, create) acts with the REQUEST
      identity: :meth:`of` for the stored buy rows the caller read and :meth:`for_products` for a
      buy being created, on the caller's open unit of work, whose session loads the packages,
      the products and the record each is read through (#1644, #2647);
    * work with no request (approval, push, hold, the operations page) acts as each buy's owner,
      on the buy's own account: :meth:`of_owners` resolves the owners with no unit open, then
      calls :meth:`of` for each owner's buys in a unit of its own.

    A sandbox account is decided by the identity, so buys of one owner on a sandbox account and
    on a live one are two owners, and fall in two groups under one key.
    """

    def __init__(self, identity: ResolvedIdentity, uow: MediaBuyUoW | AdminCreativeUoW):
        assert uow.media_buys is not None and uow.products is not None, "BuyAdapters needs an open unit of work"
        self._identity = identity
        self._uow = uow

    @classmethod
    def of_owners(cls, tenant_id: str, media_buy_ids: Sequence[str]) -> StoredBuys:
        """The stored buys *media_buy_ids*, grouped, each acting as the buy's owner on its account.

        The owners first, never nested (#1644): each buy's owner (principal and account) is read
        in a unit that closes, and each distinct owner is resolved with ``identity_of`` with
        nothing open (it opens sessions of its own). Then the typical path, in one unit: the buys
        are read, and each owner's buys go through :meth:`of`, acting for that owner; the answers
        are merged. The adapters outlive the unit: an adapter holds no session. A buy with no row
        is left out.

        Each owner resolves on its own: a buy whose owner does not (its principal is gone, its
        account refuses) is answered as unreached, carrying the refusal, so work over many buys
        goes on for the others and a single-buy flow raises it (:meth:`StoredBuys.one`).

        Raises:
            AdCPConfigurationError: An account's adapter cannot be built.
        """
        # Call-time import: tests patch src.core.database.repositories.MediaBuyUoW.
        from src.core.database.repositories import MediaBuyUoW
        from src.core.resolved_identity import identity_of

        with MediaBuyUoW(tenant_id) as uow:
            assert uow.media_buys is not None
            owner_of = uow.media_buys.owners_of(media_buy_ids)
        identities: dict[tuple[str, str | None], ResolvedIdentity] = {}
        refusals: dict[tuple[str, str | None], AdCPSalesAgentError] = {}
        for principal_id, account_id in dict.fromkeys(owner_of.values()):
            try:
                identities[principal_id, account_id] = identity_of(tenant_id, principal_id, account_id)
            except AdCPSalesAgentError as refusal:
                refusals[principal_id, account_id] = refusal
        stored_ids = [media_buy_id for media_buy_id in media_buy_ids if media_buy_id in owner_of]
        groups: list[BuyGroup] = []
        unreached: list[UnreachedBuy] = [
            UnreachedBuy(media_buy_id, UnreachedCause.OWNER_UNRESOLVED, refusals[owner_of[media_buy_id]])
            for media_buy_id in stored_ids
            if owner_of[media_buy_id] in refusals
        ]
        with MediaBuyUoW(tenant_id) as uow:
            assert uow.media_buys is not None
            row_of = {
                buy.media_buy_id: buy
                for buy in uow.media_buys.get_by_ids([i for i in stored_ids if owner_of[i] in identities])
            }
            for owner, identity in identities.items():
                answer = cls(identity, uow).of(
                    [
                        row_of[media_buy_id]
                        for media_buy_id in stored_ids
                        if owner_of[media_buy_id] == owner and media_buy_id in row_of
                    ]
                )
                groups.extend(answer.groups)
                unreached.extend(answer.unreached)
        return StoredBuys(groups=tuple(groups), unreached=tuple(unreached), requested=tuple(media_buy_ids))

    def of(self, buys: Sequence[MediaBuy]) -> StoredBuys:
        """The stored *buys*, grouped by the products their packages book, acting for this caller.

        The rows are the caller's, read on this unit of work, whose session loads the packages
        (``MediaBuy.packages``; a read of many buys loads them with the buys) and the products
        they book, in one read. A buy whose products the seller no longer holds is answered as
        unreached, so work over many buys goes on for the others. An adapter the seller cannot
        build refuses the whole work; #2895 answers a snapshot read per package instead.

        Raises:
            AdCPConfigurationError: An account's adapter cannot be built.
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
        rows: list[tuple[str | None, Product]] = []
        unreached: list[UnreachedBuy] = []
        for media_buy_id, product_ids in product_ids_of.items():
            products = [held[product_id] for product_id in product_ids if product_id in held]
            if not products:
                unreached.append(UnreachedBuy(media_buy_id, UnreachedCause.NO_PRODUCT_HELD))
                continue
            rows.extend((media_buy_id, product) for product in products)
        return StoredBuys(
            groups=_grouped(self._identity, rows), unreached=tuple(unreached), requested=tuple(product_ids_of)
        )

    def for_products(self, products: Sequence[Product]) -> StoredBuys:
        """The groups of the products a buy being created names, acting for the request's caller.

        Raises:
            AdCPConfigurationError: An account's adapter cannot be built.
        """
        return StoredBuys(groups=_grouped(self._identity, ((None, product) for product in products)))


def _grouped(identity: ResolvedIdentity, rows: Iterable[tuple[str | None, Product]]) -> tuple[BuyGroup, ...]:
    """Group (media_buy_id, product) rows by the product's connection key, acting for *identity*.

    :func:`get_adapter` is called for the first product of each group, so a read over many buys
    on one account builds one ad-server client. A buy whose products span keys lands in each
    key's group (#2483 books it across them). A row with no buy id (a buy being created) adds
    no id.
    """
    adapters: dict[ConnectionKey, Adapter] = {}
    buys: dict[ConnectionKey, dict[str, None]] = {}
    for media_buy_id, product in rows:
        key = _key(product)
        if key not in adapters:
            adapters[key] = get_adapter(identity, product)
            buys[key] = {}
        if media_buy_id is not None:
            buys[key][media_buy_id] = None
    return tuple(
        BuyGroup(key=key, identity=identity, adapter=adapter, media_buy_ids=tuple(buys[key]))
        for key, adapter in adapters.items()
    )


def _key(product: Product) -> ConnectionKey:
    """The account *product* sits on: its tenant until #2890 gives products a connection."""
    return ConnectionKey(product.tenant_id)


def _build(identity: PublicIdentity, config: AdapterConfig | None) -> Adapter:
    """The one constructor: the adapter *config* names, acting for *identity*.

    THE ACCOUNT DECIDES FIRST. A request naming a SANDBOX account is answered by the simulating
    adapter whatever ad server the record names, and the short-circuit sits above every
    adapter's construction, so a sandbox account cannot reach a live ad server by construction.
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
        TenantNotConfiguredError: There is no record, or it names no registered adapter (a
            sandbox account included: an unknown ad server is refused everywhere).
        AdCPConfigurationError: The record's settings do not validate.
    """
    if config is None:
        from src.core.database.repositories.adapter_config import TenantNotConfiguredError

        raise TenantNotConfiguredError(identity.tenant_id)
    module = _module(config)
    if identity.in_sandbox:
        logger.info(
            "[ADAPTER_SELECT] the request names a sandbox account: answering with the simulating "
            "adapter instead of the tenant's configured %r",
            config.adapter_type,
        )
        simulated = settings_of(mock, config) if module is mock else mock.Settings()
        # A copy: settings_of may answer the record's own instance.
        traffics = module.Adapter.capabilities.supports_creative_trafficking
        return _instantiate(mock.Adapter, simulated.model_copy(update={"traffics_creatives": traffics}), identity)
    return _instantiate(module.Adapter, settings_of(module, config), identity)


def _instantiate(adapter_class: type[Adapter], settings: AdapterSettings, identity: PublicIdentity) -> Adapter:
    """Construct *adapter_class*: the one line that calls an adapter's constructor.

    Everything above it (the record read, the sandbox decision, the settings read and every
    refusal) runs in every test; an in-process test stands in for the ad server here and
    nowhere else (``tests/harness/_mixins.py``, ``stand_in_builders``).
    """
    return adapter_class(settings, identity)


def _module(config: AdapterConfig) -> AdapterModule[Any]:
    """The adapter module *config* names: the one place a stored ``adapter_type`` becomes an adapter.

    The record stores a plain string, which nothing else checks against the registered adapters.

    Raises:
        UnknownAdServerError: The record names no registered adapter (a TenantNotConfiguredError).
    """
    from src.core.database.repositories.adapter_config import UnknownAdServerError

    module = ADAPTERS.get(config.adapter_type)
    if module is None:
        raise UnknownAdServerError(config.tenant_id)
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
    return settings_of(_module(config), config)


def store_settings(config: AdapterConfig, settings: AdapterSettings) -> None:
    """Store *settings* as *config*'s settings: the one write of an adapter's settings. The caller commits.

    Raises:
        AdCPInternalError: *settings* are not the ``Settings`` of the adapter *config* names.
    """
    from src.core.database.repositories.adapter_config import AdapterConfigRepository

    module = _module(config)
    if type(settings) is not module.Settings:
        raise AdCPInternalError(
            internal_detail=TypeError(f"{type(settings).__qualname__} stored on a record naming {module.ID!r}")
        )
    AdapterConfigRepository.store_settings_document(config, settings)


@overload
def edited_settings[SettingsT: AdapterSettings](
    config: AdapterConfig, module: AdapterModule[SettingsT]
) -> AbstractContextManager[SettingsT]: ...
@overload
def edited_settings(config: AdapterConfig) -> AbstractContextManager[AdapterSettings]: ...
def edited_settings(
    config: AdapterConfig, module: AdapterModule[Any] | None = None
) -> AbstractContextManager[AdapterSettings]:
    """*config*'s settings, to change in a ``with`` block: stored when the block exits cleanly. The caller commits.

    The one edit path: read with *module*'s ``Settings`` (``settings_of``), or with the record's
    own adapter's when no module is named (``stored_settings``), and written back by
    :func:`store_settings`. A block that raises stores nothing.

    Raises:
        AdCPConfigurationError: *config* names another adapter than *module*, or its settings do
            not validate.
        TenantNotConfiguredError: No module is named and *config* names no registered adapter.
    """
    return _edited(config, stored_settings(config) if module is None else settings_of(module, config))


@contextmanager
def _edited[SettingsT: AdapterSettings](config: AdapterConfig, settings: SettingsT) -> Iterator[SettingsT]:
    yield settings
    store_settings(config, settings)


def settings_of[SettingsT: AdapterSettings](module: AdapterModule[SettingsT], config: AdapterConfig) -> SettingsT:
    """The settings *config* holds for *module*: the one read of an adapter's settings.

    The factory reads a record's settings with the module's ``Settings`` before it builds the
    adapter, and code that works with one ad server's settings (GAM's sign-in, sync and
    reporting) calls this with that module, ``settings_of(gam, config)``, which is a
    ``gam.Settings``. Nothing reads the settings any other way.

    Raises:
        AdCPConfigurationError: *config* names another adapter, or its settings do not validate
            with the module's ``Settings``; for that tenant alone.
    """
    from pydantic import ValidationError

    from src.core.exceptions import AdCPConfigurationError

    details = ConfigurationDetails(tenant_id=config.tenant_id)
    if config.adapter_type != module.ID:
        raise AdCPConfigurationError(
            details=details,
            internal_detail=ValueError(f"the record names {config.adapter_type!r}, not {module.ID!r}"),
        )
    try:
        return module.Settings.model_validate(config.config_json)
    except ValidationError as exc:
        raise AdCPConfigurationError(details=details, internal_detail=exc) from exc
