"""The one factory that builds every ad-server adapter (#2523, RFC #2529 §3).

Core reaches an ad server two ways, and both end in :func:`_build`:

* **Through a product.** :func:`get_adapter` builds the adapter that serves a product, acting for
  a buyer. :class:`BuyAdapters` groups buys, stored or being created, by the connection key of
  their products' adapters (:class:`BuyGroup`).
* **Through an account.** :func:`seller_accounts` lists the seller's ad-server accounts for work
  that has no product: a seller-wide answer reads each account's adapter class.

The ``adapter_config`` record is the one source for which ad server a tenant uses; the legacy
``ad_server`` column of ``tenants`` is not mapped. There is no fallback to the mock adapter: building an adapter for a tenant with no
record, for an adapter type outside the registry, or for a registered adapter this seller cannot
build is refused with ``CONFIGURATION_ERROR``. An adapter type outside the registry is refused
everywhere; a registered one keeps answering its class-level facts.

Each adapter sits on one account, named by a :data:`ConnectionKey`. The key is the tenant until
the connections land (#2890); then it is the product's connection, and only :func:`_key` and the
relationship :func:`get_adapter` reads change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, NewType

from src.adapters import get_adapter_class
from src.adapters.base import AdServerAdapter
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel
from src.adapters.mock_ad_server import MockAdServer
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
    from src.core.resolved_identity import ResolvedIdentity

logger = logging.getLogger(__name__)

ConnectionKey = NewType("ConnectionKey", str)
"""Names the ad-server account an adapter talks to: the tenant id until #2890, then the connection."""

Adapter = MockAdServer | GoogleAdManager | Kevel


def get_adapter(identity: ResolvedIdentity, product: Product) -> Adapter:
    """The adapter that serves *product*, acting for *identity*.

    Reads the product's ad-server record through the product's own relationships, on the session
    the product was loaded on, so it opens no session of its own: a caller holding a unit of work
    loads the product through that unit and calls this while the unit is open (#1644, #2647).

    Raises:
        AdCPConfigurationError: The tenant has no ``adapter_config`` record, or the record names an
            adapter this seller cannot build.
    """
    return _build(identity, product.tenant.adapter_config)


@dataclass(frozen=True)
class AdServerAccount:
    """One ad-server account of the seller, for work that has no product.

    ``adapter_class`` answers the class-level facts (capabilities, creative formats, default
    channels and delivery measurement); :meth:`adapter` builds the adapter for a caller.
    """

    key: ConnectionKey
    adapter_class: type[AdServerAdapter]
    _config: AdapterConfig

    def adapter(self, identity: ResolvedIdentity) -> Adapter:
        """The adapter of this account, acting for *identity*."""
        return _build(identity, self._config)

    @property
    def buildable(self) -> bool:
        """Whether this seller builds the account's adapter for a live account (``_BUILDERS``).

        False for a class that is registered but not built yet, which :meth:`adapter` refuses
        unless the account is a sandbox one: Broadstreet until #2024, Triton until #2539.
        """
        return self.adapter_class in _BUILDERS

    def serves(self, product: Product) -> bool:
        """Whether *product* sits on this account."""
        return _key(product) == self.key


def adapter_class_of(product: Product, accounts: Sequence[AdServerAccount]) -> type[AdServerAdapter]:
    """The adapter class of the account in *accounts* (``seller_accounts``' answer) that serves *product*.

    The base class when the tenant has no ad-server record: no adapter channels, and the
    generic ``publisher`` delivery measurement, as a tenant with no ad server has always had.
    It answers rather than refuses because a catalog read builds no adapter, so it keeps listing
    a tenant's products without one (#2523, design decision 14). The one lookup of a product's
    class: get_products, get_product_catalog and the capabilities' channels all call it.
    """
    return next((account.adapter_class for account in accounts if account.serves(product)), AdServerAdapter)


def seller_accounts(tenant_id: str) -> list[AdServerAccount]:
    """The seller's ad-server accounts: none without an ``adapter_config`` record, else one.

    Reads the record detached, in a session of its own, so call it before opening a unit of work.
    An account whose adapter this seller cannot build (Broadstreet until #2024, Triton until
    #2539) is listed: its class-level facts still answer, and :meth:`AdServerAccount.adapter`
    refuses the build.

    Raises:
        AdCPConfigurationError: The record names an adapter type outside the registry.
    """
    from src.core.database.repositories.adapter_config import read_adapter_config

    config = read_adapter_config(tenant_id)
    if config is None:
        return []
    return [
        AdServerAccount(
            key=ConnectionKey(tenant_id), adapter_class=get_adapter_class(config.adapter_type), _config=config
        )
    ]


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


def _build(identity: ResolvedIdentity, config: AdapterConfig | None) -> Adapter:
    """The one constructor: the adapter *config* names, acting for *identity*.

    THE ACCOUNT DECIDES FIRST. A request naming a SANDBOX account is answered by the simulating
    adapter whatever ad server the record names, and the short-circuit sits above the registry
    lookup and every builder, so a sandbox account cannot reach a live ad server by construction.
    Pinned AdCP ``docs/media-buy/advanced-topics/sandbox.mdx`` (3.2.7):

    * :11 "Sandbox is account-level, not per-request. Once a request references a sandbox
      account, the entire request is treated as sandbox."
    * :232 "MUST NOT make real ad platform API calls (no real orders, line items, etc.)".
    * :235 "MUST return realistic response shapes with simulated data", which is why this
      ROUTES rather than refuses.

    ``accounts.sandbox`` is the ONLY input, per :224 "Sandbox mode is determined solely by the
    account reference", and per critical pattern #11.
    """
    if config is None:
        from src.core.database.repositories.adapter_config import TenantNotConfiguredError

        raise TenantNotConfiguredError(identity.tenant_id)
    if identity.in_sandbox:
        logger.info(
            "[ADAPTER_SELECT] the request names a sandbox account: answering with the simulating "
            "adapter instead of the tenant's configured %r",
            config.adapter_type,
        )
        return _BUILDERS[MockAdServer](config, identity)
    builder = _BUILDERS.get(get_adapter_class(config.adapter_type))
    if builder is None:
        # Registered, but not built from its configuration yet: refused, never simulated.
        raise AdCPConfigurationError(
            internal_detail=ValueError(
                f"tenant {config.tenant_id} names adapter type {config.adapter_type!r}, which this seller cannot build"
            )
        )
    return builder(config, identity)


def _simulating_adapter_config(config: AdapterConfig) -> dict[str, object]:
    """The configuration the SIMULATING adapter runs under, read from the tenant's record.

    One spelling for the two ways the mock is chosen: the tenant configured it, or the account is
    a sandbox account. ``mock_manual_approval_required`` is ``NOT NULL`` (migration
    ``e38f2f6f395a``), so it is read as is.
    """
    return {
        "enabled": True,
        "manual_approval_required": config.mock_manual_approval_required,
        # The fault injection the simulating adapter raises (docs/adapters/mock/README.md),
        # carried from the record so the adapter never reads it again: a read of its own inside
        # the caller's open unit of work would close that unit's session.
        "test_behavior": (config.config_json or {}).get("test_behavior", {}),
    }


def _build_mock(config: AdapterConfig, identity: ResolvedIdentity) -> MockAdServer:
    """The simulating adapter, for a tenant that configured it or for a sandbox account.

    A sandbox account stands in for the ad server the record names, so the simulator carries
    that ad server's one creative fact: when it takes creatives onto booked orders (GAM), the
    simulator does too, and the push, the approval's upload and the hold reach the simulator.
    A tenant that configured the mock gets the mock as it is, which takes none.

    Raises:
        AdCPConfigurationError: A sandbox account stands in for an adapter type outside the
            registry: an unknown ad server is refused everywhere.
    """
    tenant = identity.tenant
    stands_in_for = get_adapter_class(config.adapter_type) if identity.in_sandbox else None
    return MockAdServer(
        _simulating_adapter_config(config),
        identity.principal,
        tenant_id=tenant.tenant_id,
        order_name_template=tenant.order_name_template,
        tenant_ai_config=tenant.ai_config,
        traffics_creatives=stands_in_for is not None and stands_in_for.capabilities.supports_creative_trafficking,
    )


def _build_gam(config: AdapterConfig, identity: ResolvedIdentity) -> GoogleAdManager:
    """The GAM adapter on the tenant's network, with the principal's advertiser on it.

    The advertiser is the principal's own answer (``Principal.get_adapter_id``), the one reader
    of its platform mappings.
    """
    from src.core.database.repositories.adapter_config import AdapterConfigRepository

    adapter_config: dict[str, object] = {"enabled": True, **AdapterConfigRepository.get_gam_config(config)}
    advertiser_id = identity.principal.get_adapter_id("gam")
    adapter_config["company_id"] = advertiser_id
    trafficker_id = adapter_config.get("trafficker_id")
    return GoogleAdManager(
        adapter_config,
        identity.principal,
        # A record with no network code is refused by the adapter itself, with the field named
        # (``_require_config(field="network_code")``), as CONFIGURATION_ERROR.
        network_code=config.gam_network_code or "",
        advertiser_id=advertiser_id,
        trafficker_id=trafficker_id if isinstance(trafficker_id, str) else None,
        tenant_id=identity.tenant_id,
        targeting_config=AdapterConfigRepository.get_gam_targeting_config(config),
        naming_templates=AdapterConfigRepository.get_gam_naming_templates(config),
        tenant_ai_config=identity.tenant.ai_config,
    )


def _build_kevel(config: AdapterConfig, identity: ResolvedIdentity) -> Kevel:
    adapter_config: dict[str, object] = {
        "enabled": True,
        "network_id": config.kevel_network_id or "",
        "api_key": config.kevel_api_key or "",
        # Default to True (require approval) for safety
        "manual_approval_required": (
            config.kevel_manual_approval_required if config.kevel_manual_approval_required is not None else True
        ),
    }
    return Kevel(adapter_config, identity.principal, tenant_id=identity.tenant_id)


#: The adapter classes this seller builds, keyed by class so a registry alias (``gam``) builds
#: what its canonical name builds. A registered class missing here is refused, never simulated:
#: Broadstreet until #2024 builds it from its configuration, Triton until #2539 repairs its live
#: adapter (a sandbox account on either still gets the simulating adapter, decided first).
_BUILDERS: Mapping[type[AdServerAdapter], Callable[[AdapterConfig, ResolvedIdentity], Adapter]] = {
    MockAdServer: _build_mock,
    GoogleAdManager: _build_gam,
    Kevel: _build_kevel,
}
