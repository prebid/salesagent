"""The one factory that builds every ad-server adapter (#2523, RFC #2529 §3).

Core reaches an ad server two ways, and both end in :func:`_build`:

* **Through a product.** :func:`get_adapter` builds the adapter that serves a product, acting for
  a buyer. :class:`BuyAdapters` answers the adapter of a buy, stored or being created. A buy sits
  on one ad-server account until #2483 books one buy across keys.
* **Through an account.** :func:`seller_accounts` lists the seller's ad-server accounts for work
  that has no product: seller-wide answers read the accounts' adapter classes
  (:func:`seller_adapter_classes`).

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
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, NewType

from src.adapters import find_adapter_class, get_adapter_class
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel
from src.adapters.mock_ad_server import MockAdServer
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError, AdCPPersistedStateError
from src.core.schemas import Error

if TYPE_CHECKING:
    from src.adapters.base import AdServerAdapter
    from src.core.database.models import AdapterConfig, Product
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

    def serves(self, product: Product) -> bool:
        """Whether *product* sits on this account."""
        return _key(product) == self.key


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


def seller_adapter_classes(tenant_id: str) -> list[type[AdServerAdapter]]:
    """The distinct adapter classes of the seller's ad-server accounts, for a seller-wide answer.

    The one derivation; each caller keeps its own reduction over the classes (the union of
    formats, the capability merge, whether any traffics creatives). Reads as
    :func:`seller_accounts` does, so call it before opening a unit of work.

    Raises:
        AdCPConfigurationError: The record names an adapter type outside the registry.
    """
    return list(dict.fromkeys(account.adapter_class for account in seller_accounts(tenant_id)))


class BuyAdapters:
    """The adapter of each buy's ad-server account, for one request.

    The one entry point for work on a buy: :meth:`for_products` for a buy being created, from the
    products the request names, and :meth:`of` for a stored buy, from the products its packages
    book. Every buy of a request sits on the tenant's one account, the key until #2890, so one
    adapter is built and reused for every buy, and a read over many buys builds one ad-server
    client. Construct it on an open unit of work and use it while the unit is open: the products,
    and the record each is read through, are loaded on that unit's session (#1644, #2647). A
    caller holding no unit opens one through :meth:`open`.
    """

    def __init__(self, identity: ResolvedIdentity, uow: MediaBuyUoW | AdminCreativeUoW):
        assert uow.media_buys is not None and uow.products is not None, "BuyAdapters needs an open unit of work"
        self._identity = identity
        self._media_buys = uow.media_buys
        self._products = uow.products
        self._built: Adapter | None = None

    @classmethod
    @contextmanager
    def open(cls, identity: ResolvedIdentity) -> Iterator[BuyAdapters]:
        """:class:`BuyAdapters` on a unit of work of its own, for a caller holding none.

        The adapters it answers are used after the unit closes: an adapter holds no session.
        """
        # Call-time import: tests patch src.core.database.repositories.MediaBuyUoW.
        from src.core.database.repositories import MediaBuyUoW

        with MediaBuyUoW(identity.tenant_id) as uow:
            yield cls(identity, uow)

    def of(self, media_buy_id: str) -> Adapter:
        """The adapter of the account the stored buy *media_buy_id*'s packages book products on.

        Raises:
            AdCPPersistedStateError: The seller no longer holds any product the buy's packages book.
            AdCPConfigurationError: The account's adapter cannot be built.
        """
        product_ids = sorted(
            {package.product_id for package in self._media_buys.get_stored_packages(media_buy_id) if package.product_id}
        )
        return self._adapter(self._products.list_by_ids(product_ids), media_buy_id=media_buy_id)

    def reachable(self, media_buy_ids: Sequence[str], advisories: list[Error]) -> dict[str, Adapter]:
        """The adapter of each stored buy the seller can still reach, for work over many buys.

        A buy :meth:`of` refuses because its products are gone is left out, logged, and its
        refusal appended to *advisories*, so the work goes on for the other buys and a read
        reports that one in ``errors[]``. An adapter the seller cannot build refuses the whole
        work; #2895 answers that per buy instead.
        """
        adapters: dict[str, Adapter] = {}
        for media_buy_id in media_buy_ids:
            try:
                adapters[media_buy_id] = self.of(media_buy_id)
            except AdCPPersistedStateError as refusal:
                logger.warning("[ADAPTER_SELECT] media buy %s reaches no ad server: %r", media_buy_id, refusal)
                advisories.append(Error.from_exception(refusal))
        return adapters

    def for_products(self, products: Sequence[Product]) -> Adapter:
        """The adapter of the account *products*, the ones a buy being created names, sit on.

        Raises:
            AdCPConfigurationError: The account's adapter cannot be built.
        """
        return self._adapter(products, media_buy_id=None)

    def _adapter(self, products: Sequence[Product], *, media_buy_id: str | None) -> Adapter:
        """The adapter of the account *products* sit on.

        CEILING: a buy sits on one ad-server account until #2483 books one buy across keys. The
        key is the tenant until #2890 (:func:`_key`), and *products* come from this unit's
        tenant-scoped repository, so every product here sits on the same account and any one
        of them reaches its record. Several keys arrive only with #2890 and #2892.

        No product at all means the buy's packages book products the seller no longer holds, a
        defect in the seller's store. CONFIGURATION_ERROR, terminal (pinned AdCP 3.2.7
        ``enums/error-code.json``): "The seller's deployment is misconfigured in a way that
        prevents handling the request — the buyer cannot fix it, retrying will not help, and
        reporting to the seller's operator is the only remediation."
        """
        if not products:
            raise AdCPPersistedStateError(
                details=ConfigurationDetails(media_buy_id=media_buy_id),
                internal_detail=LookupError(f"media buy {media_buy_id} books no product the seller holds"),
            )
        if self._built is None:
            self._built = get_adapter(self._identity, products[0])
        return self._built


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
    * :229 "MUST NOT make real ad platform API calls (no real orders, line items, etc.)".
    * :232 "MUST return realistic response shapes with simulated data", which is why this
      ROUTES rather than refuses.

    ``accounts.sandbox`` is the ONLY input, per :221 "Sandbox mode is determined solely by the
    account reference", and per critical pattern #11.
    """
    if config is None:
        raise AdCPConfigurationError(
            internal_detail=LookupError(f"tenant {identity.tenant_id} has no adapter_config record")
        )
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
    """
    tenant = identity.tenant
    adapter = MockAdServer(
        _simulating_adapter_config(config),
        identity.principal,
        tenant_id=tenant.tenant_id,
        order_name_template=tenant.order_name_template,
        tenant_ai_config=tenant.ai_config,
    )
    stands_in_for = find_adapter_class(config.adapter_type) if identity.in_sandbox else None
    if stands_in_for is not None and stands_in_for.capabilities.supports_creative_trafficking:
        adapter.simulate_creative_trafficking()
    return adapter


def _build_gam(config: AdapterConfig, identity: ResolvedIdentity) -> GoogleAdManager:
    """The GAM adapter on the tenant's network, with the principal's advertiser on it.

    The advertiser comes from the principal's platform mappings, nested under
    ``google_ad_manager`` or, in the older format, at the root as ``gam_advertiser_id``.
    """
    from src.core.database.repositories.adapter_config import AdapterConfigRepository

    adapter_config: dict[str, object] = {"enabled": True, **AdapterConfigRepository.get_gam_config(config)}
    mappings = identity.principal.platform_mappings or {}
    advertiser_id = mappings.get("google_ad_manager", {}).get("advertiser_id") or mappings.get("gam_advertiser_id")
    adapter_config["company_id"] = advertiser_id
    trafficker_id = adapter_config.get("trafficker_id")
    return GoogleAdManager(
        adapter_config,
        identity.principal,
        # A record with no network code is refused by the adapter itself, with the field named
        # (``_require_config(field="network_code")``), as CONFIGURATION_ERROR.
        network_code=config.gam_network_code or "",
        advertiser_id=advertiser_id if isinstance(advertiser_id, str) else None,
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
