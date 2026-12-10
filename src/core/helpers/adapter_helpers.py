"""The one module that chooses the ad-server connection for every adapter call.

RFC #2529 §3 "Connections and placements" (#2890). A tenant has ad-server connections and
each product names exactly one (``products.connection_id``). This module answers every
"which connection" question, and nothing else chooses one: the reads that enumerate a tenant's
connections and the adapter constructors are importable here alone (``ruff-connection.toml``).

- :func:`get_adapter` builds the adapter of the products' connection, the only constructor for
  buyer and buy work, and :func:`catalog_adapter` the GAM adapter for operator catalog work;
- :func:`connection_of` is that connection, for the other facts a buy reads off it;
- :func:`get_adapters` builds one adapter per connection for a request over several buys;
- :func:`seller_adapter_classes` answers seller-wide questions, one class per connection,
  :func:`seller_connections` the ones that read the connections themselves, and
  :func:`seller_uses_gam` whether any of them is a GAM network;
- :func:`tenant_connection` is the tenant's one connection, or none before it chooses an ad
  server, for the operator pages that show one until #2892;
- :func:`operator_connection` hands an operator view the connection its route names,
  :func:`gam_connections` hands a cross-tenant job every GAM network, and :func:`require_gam`
  refuses a connection that is not a connected GAM network.

There is no fallback to the mock adapter: an adapter type the seller cannot build is a
deployment misconfiguration, refused with ``CONFIGURATION_ERROR``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from src.adapters import AdServerAdapter
    from src.core.database.models import AdServerConnection, Tenant
    from src.core.database.repositories.ad_server_connection import ConnectionRepository
    from src.core.resolved_identity import ResolvedIdentity
    from src.core.schemas import Format, Principal
    from src.core.tenant_context import TenantContext
    from src.core.utils.mcp_client import SignMcpAttempt


from src.adapters.google_ad_manager import GoogleAdManager
from src.adapters.kevel import Kevel
from src.adapters.mock_ad_server import MockAdServer as MockAdServerAdapter
from src.adapters.triton_digital import TritonDigital
from src.core.errors.details import CapabilityRefusalDetails
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPConfigurationError

logger = logging.getLogger(__name__)


# ``build_agent_config`` and its ``_HasAgentFields`` Protocol used to sit here.
# salesagent-4n88 (#1802) deleted them: both registries that built an adcp
# ``AgentConfig`` for ``ADCPMultiAgentClient`` now dial the guarded MCP seam
# (``src.core.utils.operator_mcp.call_operator_mcp_tool``), so nothing
# constructs one any more. Keeping a second, unreachable way to build agent
# auth would be the duplication the CLAUDE.md DRY invariant forbids.
#
# ``raise_mapped_adcp_error`` went with them, one release late. This comment used to
# exempt it -- "the registries still catch the SDK's own ADCPError and delegate the
# mapping here" -- and that was false in three places at once: neither registry catches
# ``ADCPError`` or imports this module, the function's own docstring named two callers that
# did not exist, and ``outbound_error_mapping.py`` already described it as deleted while it
# was still here. ``raise_mapped_outbound_error`` is what the registries actually call
# (``creative_agent_registry.py:525``). It was also the second of the two raise sites
# passing a plain dict as ``details``, which no longer constructs.


def request_signer_for_tenant(*, tenant_id: str | None) -> SignMcpAttempt | None:
    """The ONE place that decides whether *tenant_id*'s outbound agent calls are signed.

    Returns the ``adcp/request-signing/v1`` signing CALLBACK the tenant signs
    with, or ``None`` when this tenant honestly signs nothing. Both agent
    registries (``CreativeAgentRegistry``, ``SignalsAgentRegistry``) call THIS
    rather than each re-deriving the posture, so a future call site cannot
    silently skip RFC 9421 request signing (#1291 C3) and the two registries
    cannot drift apart on when a tenant signs. They previously held three
    independent copies of the gate below, and they had ALREADY drifted: the
    creative registry spelled the key-presence half ``signing_key_backed(repo,
    now=now).signs``, whose ``_private_half_unresolvable_because`` conjunct folds an
    unreadable private half into ``False`` -- so one registry raised on a
    broken KEK while the other dialled unsigned, on the same tenant, in the
    same deployment. That is precisely the failure a single home makes
    unconstructible.

    Consumed by the SSRF-guarded MCP seam, which is the only thing in ``src/``
    that dials another agent::

        await call_operator_mcp_tool(
            agent_url, tool, arguments,
            sign=request_signer_for_tenant(tenant_id=tenant_id),
        )

    A CALLBACK, not the strategy object, and the return type is exactly
    ``call_mcp_tool``'s ``sign=`` parameter type
    (:class:`~src.core.utils.mcp_client.SignMcpAttempt`), so the answer drops
    into the only thing anyone does with it and mypy checks the fit. Handing
    back the strategy instead would make every call site write ``signer
    .build_signed_headers if signer is not None else None`` -- re-scattering,
    once per dial, the very conditional this function exists to own; four call
    sites across the two registries want the callback and nothing in ``src/``
    wants the strategy. Narrowing also keeps the crypto pinned: a caller
    holding a :class:`~src.core.signing.request_signer.RequestSignerStrategy`
    could mint headers OUTSIDE the guarded transport, which defeats the
    per-message, per-retry ``created``/``nonce`` the seam exists to compute
    over the exact bytes on the wire.
    (:func:`~src.core.signing.outbound.delivery_signer_for_tenant` returns a
    strategy for the WEBHOOK direction because its senders genuinely need the
    object; that asymmetry is the callers', not an inconsistency.)

    THIS FUNCTION BUILDS NO CLIENT. Its predecessor
    (``build_adcp_multi_agent_client``) constructed an ``ADCPMultiAgentClient``
    and handed it a ``SigningConfig``, which put an un-pinned dialer -- no
    resolve-once IP pin, no redirect refusal, no port policy -- beside the
    guarded egress seam; #1802 banned constructing that client for exactly that
    reason (``ruff-egress.toml``, ``adcp.ADCPMultiAgentClient``). Yielding a
    *callback* instead lets the signature be computed INSIDE the guarded
    transport, per HTTP message and per retry, over the exact bytes that go on
    the wire (:func:`src.core.utils.mcp_client._install_signing_hook`) -- which
    is also what RFC 9421's replay-rejectable ``nonce`` requires and what the
    SDK's operation-name ContextVar could never deliver on the MCP transport
    (adcontextprotocol/adcp-client-python#1017).

    THE POSTURE GATE, unchanged from that predecessor -- a tenant signs only
    when BOTH hold:

    * an ACTIVE ``request_signing`` key exists for the tenant at *now*; and
    * the tenant's canonical origin is publishable (``https://``). A signature
      no conformant receiver could ever resolve a key for is worse than sending
      nothing (security.mdx @ pinned :1226) -- the same gate
      :func:`~src.core.signing.posture.webhook_signing_posture` applies in the
      webhook direction (C1). Deliberately parallel to it rather than shared:
      that one answers what posture to ADVERTISE and returns a posture block;
      this one answers what to DO and returns a signer.

    ``tenant_id is None`` (a caller with no tenant in scope yet -- e.g. a
    connectivity smoke-check against an as-yet-unsaved agent config) yields
    ``None`` and dials unsigned, same as before this seam existed.

    NO SILENT DOWNGRADE. Once the gate says this tenant signs, a strategy that
    cannot be built RAISES ``AdCPConfigurationError`` (from
    :func:`~src.core.signing.provider.resolve_signing_material`: a revoked key,
    a private half this deployment cannot decrypt, a forbidden ref scheme, or
    the published-JWK tripwire). The predecessor swallowed that exception and
    dialled unsigned, so a broken KEK downgraded every outbound call silently
    and looked identical to a tenant that had simply never provisioned a key.
    :func:`~src.core.signing.posture.signing_key_backed` is NOT used for the
    key-presence half for the same reason: its ``signs`` field folds that
    failure into ``False`` (it answers "what may this tenant honestly
    declare", where degrading is right); here degrading is the defect.

    The signing imports are function-local because the signing layer pulls in
    the ORM and ``adcp.signing``; module scope would put that on every import
    of this helper, including admin call sites that only read adapter config.
    They are spelled as dotted-path module imports because
    ``src/core/signing/__init__.py`` deliberately re-exports nothing.
    """
    if tenant_id is None:
        return None

    from datetime import UTC, datetime

    from src.core.signing.algorithms import REQUEST_SIGNING
    from src.core.signing.outbound import signing_repo
    from src.core.signing.posture import origin_is_publishable
    from src.core.signing.provider import resolve_signing_material, signing_config_from_material
    from src.core.signing.request_signer import RequestSignerStrategy

    now = datetime.now(UTC)
    with signing_repo(tenant_id) as repo:
        if repo is None:
            return None
        # Both halves of the gate are read on the repository's OWN transaction,
        # so a rotation cannot be observed from one side and the host from the
        # other (SigningKeyRepository.canonical_origin).
        if repo.active_at(now=now, purpose=REQUEST_SIGNING) is None:
            return None
        if not origin_is_publishable(repo.canonical_origin()):
            return None
        material = resolve_signing_material(repo, tenant_id=tenant_id, purpose=REQUEST_SIGNING, now=now)

    # Projected after the session closes: signing_repo's session is scoped to the
    # key read, and this projection is pure. The bound method keeps the strategy
    # (and its key material) alive; no repository outlives the ``with``, so no
    # pooled connection is parked on an agent's latency (#1757).
    return RequestSignerStrategy(signing_config_from_material(material)).build_signed_headers


class OnConnection(Protocol):
    """Anything that sits on one of its tenant's connections: a product row, or a package's product."""

    @property
    def tenant_id(self) -> str: ...

    @property
    def connection_id(self) -> str: ...


Adapter = MockAdServerAdapter | GoogleAdManager | Kevel | TritonDigital


def connection_of(
    tenant_id: str, products: Sequence[OnConnection], connections: ConnectionRepository | None
) -> AdServerConnection:
    """The one connection *products* sit on, read through *connections* or in a session of its own.

    For the facts a buy reads off its connection besides the adapter, such as the GAM network's
    currencies; :func:`get_adapter` builds the adapter from it.

    Products on different connections are refused with ``UNSUPPORTED_FEATURE`` until #2483 books
    one buy across several (RFC #2529 §3). A tenant has one connection until #2892, so this
    refusal cannot fire before then.

    No products is refused with ``CONFIGURATION_ERROR``: a completed buy can outlive the products
    it booked (``products.delete_product`` refuses only while a buy is live), and then nothing
    names its connection. #2891 records the connection on the buy, which removes this case.
    """
    from src.core.database.repositories.ad_server_connection import read_connections

    connection_ids = {product.connection_id for product in products}
    if not connection_ids:
        raise AdCPConfigurationError(
            internal_detail=LookupError("no product names the connection: the buy's booked products are gone")
        )
    if len(connection_ids) > 1:
        raise AdCPCapabilityNotSupportedError(
            details=CapabilityRefusalDetails(capability="media_buy_across_ad_server_connections")
        )
    if connections is not None:
        return connections.get_many(connection_ids)[0]
    return read_connections(tenant_id, connection_ids)[0]


def get_adapter(
    identity: ResolvedIdentity,
    products: Sequence[OnConnection],
    *,
    connections: ConnectionRepository | None = None,
) -> Adapter:
    """The adapter of the connection *products* sit on, acting for *identity*.

    The only constructor of an adapter. *products* is non-empty: a buy's products, or one
    product. A caller holding a unit of work open passes its ``uow.connections``, because the
    first ``get_db_session()`` opened inside an open unit closes that unit's session (#1644,
    #2647); every other caller lets this read the connection in a session of its own.

    THE ACCOUNT DECIDES FIRST. A request naming a SANDBOX account is answered by the simulating
    adapter whatever ad server the connection names, and the short-circuit sits above every
    live branch, so a sandbox account cannot reach a live ad server by construction. Pinned
    AdCP ``docs/media-buy/advanced-topics/sandbox.mdx``:

    * :11 "Sandbox is account-level, not per-request. Once a request references a sandbox
      account, the entire request is treated as sandbox."
    * :229 "MUST NOT make real ad platform API calls (no real orders, line items, etc.)".
    * :232 "MUST return realistic response shapes with simulated data", which is why this
      ROUTES rather than refuses.

    ``accounts.sandbox`` is the ONLY input, per :221 "Sandbox mode is determined solely by the
    account reference", and per critical pattern #11.

    Raises:
        AdCPCapabilityNotSupportedError: The products sit on different connections.
        AdCPConfigurationError: No product is given, or the connection names an adapter type the
            seller cannot build.
    """
    from src.adapters import get_adapter_class

    connection = connection_of(identity.tenant_id, products, connections)
    if identity.in_sandbox:
        logger.info(
            "[ADAPTER_SELECT] the request names a sandbox account: answering with the simulating "
            "adapter instead of connection %s (%r)",
            connection.connection_id,
            connection.adapter_type,
        )
        return _mock_adapter(_simulating_adapter_config(connection), identity.principal, identity.tenant)
    adapter_class = get_adapter_class(connection.adapter_type)
    builder = _BUILDERS.get(adapter_class)
    if builder is None:
        # Registered, but not built from a connection yet (#2523): refused, never simulated.
        raise AdCPConfigurationError(
            internal_detail=ValueError(
                f"connection {connection.connection_id} names adapter type {connection.adapter_type!r}, "
                "which this seller cannot build"
            )
        )
    return builder(connection, identity)


def get_adapters[K](
    identity: ResolvedIdentity,
    products_by_key: Mapping[K, Sequence[OnConnection]],
    *,
    connections: ConnectionRepository | None = None,
) -> dict[K, Adapter]:
    """:func:`get_adapter` for each key's products, one adapter per connection they sit on.

    For a request over several buys (delivery, a list's snapshots): each buy gets the adapter
    of its own products' connection, and buys on the same connection share one adapter.
    """
    by_connection: dict[str, Adapter] = {}
    adapters: dict[K, Adapter] = {}
    for key, products in products_by_key.items():
        connection_id = connection_of(identity.tenant_id, products, connections).connection_id
        if connection_id not in by_connection:
            by_connection[connection_id] = get_adapter(identity, products, connections=connections)
        adapters[key] = by_connection[connection_id]
    return adapters


def seller_adapter_classes(tenant_id: str, *, session: Session | None = None) -> Mapping[str, type[AdServerAdapter]]:
    """Each of the seller's connections, by id, with its adapter class: seller-wide answers.

    Capabilities take the union across them, and adapter-served formats the concatenation.
    *session* as :func:`seller_connections` takes it.

    Raises:
        AdCPConfigurationError: A connection names an adapter type outside the registry.
    """
    from src.adapters import get_adapter_class

    return {
        connection.connection_id: get_adapter_class(connection.adapter_type)
        for connection in seller_connections(tenant_id, session=session)
    }


def seller_connections(tenant_id: str, *, session: Session | None = None) -> list[AdServerConnection]:
    """Every connection of the seller, for seller-wide answers about the connections themselves.

    Tenant status, the setup checklist and admin listings read a connection's credentials and
    settings; :func:`seller_adapter_classes` reads only its adapter class. A caller holding a
    session open passes it, because the first ``get_db_session()`` opened inside an open one
    closes it (#1644); every other caller gets the connections read detached in a session of
    their own.
    """
    from src.core.database.repositories.ad_server_connection import list_tenant_connections, read_tenant_connections

    if session is not None:
        return list_tenant_connections(session, tenant_id)
    return read_tenant_connections(tenant_id)


def tenant_connection(tenant_id: str, *, session: Session | None = None) -> AdServerConnection | None:
    """The tenant's connection, or None while it has chosen no ad server, for pages that show one.

    Ceiling: a tenant has at most one connection until #2892 (uq_ad_server_connections_tenant),
    which gives these pages a connection list and deletes this function. Until then a second
    connection fails here loudly rather than being chosen silently. *session* as
    :func:`seller_connections` takes it.
    """
    connections = seller_connections(tenant_id, session=session)
    if not connections:
        return None
    (connection,) = connections
    return connection


def seller_uses_gam(tenant_id: str, *, session: Session | None = None) -> bool:
    """Whether any of the seller's connections is a Google Ad Manager network, connected or not.

    *session* as :func:`seller_connections` takes it.
    """
    return any(
        connection.adapter_type == "google_ad_manager" for connection in seller_connections(tenant_id, session=session)
    )


def operator_connection(tenant_id: str, connection_id: str) -> AdServerConnection:
    """The connection an operator view or a scheduled job names, read detached in a session of its own.

    Admin catalog pages and the inventory sync reach no product and act for no buyer, so they
    name the connection itself (RFC #2529 §3). Call it where no unit of work is open.

    Raises:
        ConnectionNotFound: The tenant has no such connection.
    """
    from src.core.database.repositories.ad_server_connection import read_connections

    return read_connections(tenant_id, [connection_id])[0]


def gam_connections(session: Session, *, connected_only: bool = True) -> list[tuple[Tenant, AdServerConnection]]:
    """Every GAM network of every active tenant, with its tenant, for cross-tenant jobs.

    *connected_only* keeps the networks with a network code and credentials. Read on the
    caller's *session*, which a job keeps open while it works through the list.
    """
    from src.core.database.repositories.ad_server_connection import list_gam_connections

    return list_gam_connections(session, connected_only=connected_only)


def catalog_adapter(
    connection: AdServerConnection,
    *,
    presented_credentials: Mapping[str, object] | None = None,
    network_code: str | None = None,
) -> GoogleAdManager:
    """The GAM adapter for operator catalog work on *connection*: inventory sync, advertiser lookup.

    The factory's operator form (RFC #2529 §3: "Operator work that no product reaches, such as
    catalog sync and Test Connection, names the connection instead"). It acts for no buyer, so
    its principal is the system and it names no advertiser.

    Test Connection authenticates with the credentials the operator is testing before they are
    saved: *presented_credentials* (the keys ``build_gam_config_from_adapter`` builds) and the
    *network_code* it detected replace the stored ones, and the stored connection need not be a
    connected GAM network yet.

    Raises:
        GAMNotConnected: The connection is not a connected GAM network, and no credentials
            were presented.
    """
    from src.core.database.repositories.ad_server_connection import ConnectionRepository
    from src.core.schemas import Principal as PrincipalSchema

    if presented_credentials is None:
        require_gam(connection)
        config = ConnectionRepository.get_gam_config(connection)
        trafficker_id = connection.gam_trafficker_id or None
    else:
        config = dict(presented_credentials)
        trafficker_id = None
    return GoogleAdManager(
        config,
        PrincipalSchema(principal_id="system", name="System", platform_mappings={}),
        network_code=network_code or connection.gam_network_code or "",
        advertiser_id=None,
        trafficker_id=trafficker_id,
        tenant_id=connection.tenant_id,
        connection_id=connection.connection_id,
        targeting_config=ConnectionRepository.get_gam_targeting_config(connection),
        tenant_ai_config=None,  # names no order, so no AI configuration is read
    )


def require_gam(connection: AdServerConnection) -> AdServerConnection:
    """*connection*, which must be a GAM network with credentials, for the code that builds its own GAM client.

    Raises:
        GAMNotConnected: The connection is not GAM, or stores no network code or no credentials.
    """
    from src.core.database.repositories.ad_server_connection import ConnectionRepository
    from src.core.operator_errors import GAMNotConnected

    if not ConnectionRepository.is_gam_connected(connection):
        raise GAMNotConnected(f"Connection {connection.connection_id} is not a GAM connection")
    return connection


def adapter_served_creative_formats(tenant_id: str) -> list[Format]:
    """The creative formats the seller's ad-server adapters serve themselves.

    THE ONE READ of an adapter's own catalogue, and the second half of what the seller
    serves: ``CreativeAgentRegistry`` answers for the agents it DIALS, this answers for the
    adapters that serve formats in process. Both consumers of a catalogue add both halves --
    ``_list_creative_formats_impl`` and ``sync_creatives`` -- so a format the compatibility
    list names is a format a creative may name (salesagent-zthsk).

    ``AdServerAdapter.creative_formats`` is a classmethod, so this needs no Principal: a format
    catalogue is a property of the adapter and the seller. One entry per adapter class, in
    connection order, so two connections of one ad server serve its catalogue once.
    """
    classes = list(dict.fromkeys(seller_adapter_classes(tenant_id).values()))
    return [fmt for adapter_class in classes for fmt in adapter_class.creative_formats(tenant_id)]


def _simulating_adapter_config(config_row: AdServerConnection) -> dict[str, object]:
    """The configuration the SIMULATING adapter runs under.

    Two callers want this, so it has one spelling: the ``mock`` branch of
    :func:`get_adapter`, where the tenant configured the simulating adapter
    deliberately, and the sandbox short-circuit, where the account's flag
    chose it. A second copy would be the duplication the DRY invariant
    forbids, and the two copies would be free to disagree about the approval
    default — which is the one decision in here.

    THE ROW IS REQUIRED, and the two defaults that used to stand here are both gone.

    ``mock_manual_approval_required`` IS NEVER UNSET ON A ROW: the column is ``NOT NULL`` with
    ``server_default false`` (migration ``e38f2f6f395a`` adds it nullable, backfills ``false``,
    then alters it) and ``models.py`` types it ``Mapped[bool]``. An ``is not None`` test on the
    column stood here and was DEAD — worse than redundant, because it ADVERTISED a NULL state
    the schema forbids, and two readers then reasoned at length about what that NULL would
    mean. There is no such state to have a meaning (salesagent-6d07f).

    AND A MISSING ROW IS NO LONGER GIVEN A DEFAULT EITHER. It used to answer ``True``, which
    fabricated an approval posture for a tenant that no production path can produce: signup
    (``admin/blueprints/public.py``), the tenant management API, ``scripts/setup/setup_tenant.py``
    and ``scripts/setup/init_database.py`` all write the row, and the only
    ``delete(AdServerConnection)`` drops the tenant in the same transaction. The one thing that
    reached the default was a TEST fixture seeding a tenant without one, and it reached it
    asymmetrically — a sandbox account was parked for approval where a non-sandbox account on
    the same tenant completed, which surfaced as two ``e2e_rest``-only failures
    (salesagent-8mynh). Inventing a value for impossible state is the defensive-default the
    repo's no-quiet-failures rule refuses, so the parameter is now non-optional and an absent
    row is a type error at the call site rather than a silent posture.

    MEASURED BEFORE REMOVING IT, not assumed: with the fixture fixed, this branch raised on
    zero of 11,979 collected integration and BDD items — the probe's message appears nowhere
    in the run's JSON report, so nothing reached it and no raise was swallowed into an error
    response.
    """
    return {
        "enabled": True,
        "manual_approval_required": config_row.mock_manual_approval_required,
        # The fault injection the simulating adapter raises (docs/adapters/mock/README.md),
        # carried from the row the caller read so the adapter never reads it again: a read
        # of its own inside the caller's open unit of work would close that unit's session.
        "test_behavior": (config_row.config_json or {}).get("test_behavior", {}),
    }


def _build_mock(connection: AdServerConnection, identity: ResolvedIdentity) -> MockAdServerAdapter:
    return _mock_adapter(_simulating_adapter_config(connection), identity.principal, identity.tenant)


def _build_gam(connection: AdServerConnection, identity: ResolvedIdentity) -> GoogleAdManager:
    """The GAM adapter for *connection*, with the principal's advertiser on that network.

    The advertiser comes from the principal's platform mappings (per principal, not per
    connection), nested under ``google_ad_manager`` or, in the older format, at the root as
    ``gam_advertiser_id``. #2892 keys it by connection.
    """
    from src.core.database.repositories.ad_server_connection import ConnectionRepository

    config: dict[str, object] = {"enabled": True, **ConnectionRepository.get_gam_config(connection)}
    mappings = identity.principal.platform_mappings or {}
    advertiser_id = mappings.get("google_ad_manager", {}).get("advertiser_id") or mappings.get("gam_advertiser_id")
    config["company_id"] = advertiser_id
    network_code = config.get("network_code")
    if not network_code or not isinstance(network_code, str):
        raise ValueError("network_code is required for GoogleAdManager adapter")
    trafficker_id = config.get("trafficker_id")
    return GoogleAdManager(
        config,
        identity.principal,
        network_code=network_code,
        advertiser_id=advertiser_id if isinstance(advertiser_id, str) else None,
        trafficker_id=trafficker_id if isinstance(trafficker_id, str) else None,
        tenant_id=identity.tenant_id,
        connection_id=connection.connection_id,
        targeting_config=ConnectionRepository.get_gam_targeting_config(connection),
        naming_templates=ConnectionRepository.get_gam_naming_templates(connection),
        tenant_ai_config=identity.tenant.ai_config,
    )


def _build_kevel(connection: AdServerConnection, identity: ResolvedIdentity) -> Kevel:
    config: dict[str, object] = {
        "enabled": True,
        "network_id": connection.kevel_network_id or "",
        "api_key": connection.kevel_api_key or "",
        # Default to True (require approval) for safety
        "manual_approval_required": (
            connection.kevel_manual_approval_required if connection.kevel_manual_approval_required is not None else True
        ),
    }
    return Kevel(config, identity.principal, tenant_id=identity.tenant_id)


def _build_triton(connection: AdServerConnection, identity: ResolvedIdentity) -> TritonDigital:
    config: dict[str, object] = {
        "enabled": True,
        "station_id": connection.triton_station_id or "",
        "api_key": connection.triton_api_key or "",
    }
    return TritonDigital(config, identity.principal, tenant_id=identity.tenant_id)


#: The adapter classes the seller builds from a connection, keyed by class so a registry alias
#: (``gam``, ``triton_digital``) builds what its canonical name builds. A registered class
#: missing here (Broadstreet) is refused, never simulated.
_BUILDERS: Mapping[type[AdServerAdapter], Callable[[AdServerConnection, ResolvedIdentity], Adapter]] = {
    MockAdServerAdapter: _build_mock,
    GoogleAdManager: _build_gam,
    Kevel: _build_kevel,
    TritonDigital: _build_triton,
}


def _mock_adapter(
    adapter_config: dict[str, object], principal: Principal, tenant: TenantContext
) -> MockAdServerAdapter:
    """The mock adapter for ``tenant``, with the tenant's order-name template and AI configuration."""
    return MockAdServerAdapter(
        adapter_config,
        principal,
        tenant_id=tenant.tenant_id,
        order_name_template=tenant.order_name_template,
        tenant_ai_config=tenant.ai_config,
    )
