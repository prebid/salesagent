"""The one factory that builds every ad-server adapter (#2523, RFC #2529 §3).

Core reaches an ad server two ways, and both end in :func:`_build`:

* **Through a product.** :func:`get_adapter` builds the adapter that serves a product, acting for
  a buyer. :func:`group_by_connection` builds one adapter per ad-server account a buy's products
  sit on.
* **Through an account.** :func:`seller_accounts` lists the seller's ad-server accounts for work
  that has no product: seller-wide answers read each account's adapter class.

The ``adapter_config`` record is the one source for which ad server a tenant uses; nothing reads
``tenants.ad_server``. There is no fallback to the mock adapter: building an adapter for a tenant with no
record, for an adapter type outside the registry, or for a registered adapter this seller cannot
build is refused with ``CONFIGURATION_ERROR``. An adapter type outside the registry is refused
everywhere; a registered one keeps answering its class-level facts.

Each adapter sits on one account, named by a :data:`ConnectionKey`. The key is the tenant until
the connections land (#2890); then it is the product's connection, and only :func:`_key` and the
relationship :func:`get_adapter` reads change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, NewType

from src.adapters import get_adapter_class
from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel
from src.adapters.mock_ad_server import MockAdServer
from src.core.exceptions import AdCPConfigurationError

if TYPE_CHECKING:
    from src.adapters.base import AdServerAdapter
    from src.core.database.models import AdapterConfig, Product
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


@dataclass(frozen=True)
class ConnectionGroup:
    """The adapter of one ad-server account, and the ids of the products on it."""

    adapter: Adapter
    product_ids: frozenset[str]


def group_by_connection(
    identity: ResolvedIdentity, products: Iterable[Product]
) -> dict[ConnectionKey, ConnectionGroup]:
    """*products* grouped by the account that serves them, with one adapter built per account.

    Products on one account share one adapter, so a buy of several products on one ad server
    builds one client. No products, no groups. Call it while the products' unit of work is open.
    """
    by_key: dict[ConnectionKey, list[Product]] = {}
    for product in products:
        by_key.setdefault(_key(product), []).append(product)
    return {
        key: ConnectionGroup(
            adapter=get_adapter(identity, on_account[0]),
            product_ids=frozenset(product.product_id for product in on_account),
        )
        for key, on_account in by_key.items()
    }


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
        return _build_mock(config, identity)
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
    tenant = identity.tenant
    return MockAdServer(
        _simulating_adapter_config(config),
        identity.principal,
        tenant_id=tenant.tenant_id,
        order_name_template=tenant.order_name_template,
        tenant_ai_config=tenant.ai_config,
    )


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
    network_code = adapter_config.get("network_code")
    if not network_code or not isinstance(network_code, str):
        raise ValueError("network_code is required for GoogleAdManager adapter")
    trafficker_id = adapter_config.get("trafficker_id")
    return GoogleAdManager(
        adapter_config,
        identity.principal,
        network_code=network_code,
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
