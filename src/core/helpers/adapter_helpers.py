"""Adapter instance creation and configuration helpers."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.adapters import AdServerAdapter
    from src.core.adapter_types import AdServerConnection, ConnectionConfig, ProductConfig
    from src.core.database.models import AdapterConfig as DBAdapterConfig
    from src.core.database.models import Tenant as DBTenant
    from src.core.resolved_identity import ResolvedIdentity
    from src.core.schemas import AdapterGetMediaBuyDeliveryResponse, Format
    from src.core.tenant_context import TenantContext
    from src.core.utils.mcp_client import SignMcpAttempt

    type TenantLike = DBTenant | TenantContext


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


def _resolve_tenant_id_and_fallback_adapter(tenant: TenantLike) -> tuple[str, str]:
    """Extract tenant_id and the tenant.ad_server fallback adapter type.

    Takes the ORM model (Tenant) or the TenantContext off the identity; both carry the
    two columns. This is the pre-AdapterConfig fallback only — callers needing the
    authoritative adapter type must go through ``resolve_tenant_adapter_type``.
    """
    return tenant.tenant_id, tenant.ad_server or "mock"


def resolve_tenant_adapter_type(tenant: TenantLike) -> str:
    """Resolve the authoritative ad-server adapter type for a tenant.

    ``AdapterConfig.adapter_type`` wins when a row exists, falling back to
    ``tenant.ad_server``/``tenant["ad_server"]`` otherwise. The rule is
    :func:`adapter_context_of`'s, which ``get_adapter()`` (through ``build_adapter``) and the
    principal-free ``get_adapter_class_for_tenant()`` read path both apply, so the two can
    never diverge (salesagent-dn2s: divergent tenant-adapter-type resolution copies would
    only half-close INV-4).

    Args:
        tenant: Tenant context (dict or ORM model).
    """
    return resolve_adapter_context(tenant).adapter_type


@dataclass(frozen=True)
class AdapterContext:
    """Who the tenant is and which adapter answers for it — resolved once.

    Every adapter-facing helper needs the same three facts, and each used to
    re-derive them inline. That is not merely repetitive: the steps must agree,
    because ``adapter_type`` selects the class while ``tenant_id`` selects the
    config row, and two helpers resolving differently would read one tenant's
    column while acting as another's adapter.
    """

    tenant: TenantLike
    adapter_type: str
    tenant_id: str


def resolve_adapter_context(tenant: TenantLike) -> AdapterContext:
    """The ONE resolve every adapter helper starts from (#1721 Lane B, step 4.1).

    Reads the tenant's ``adapter_config`` row in a session of its own; a caller that holds the
    row already calls :func:`adapter_context_of`.
    """
    from src.core.database.repositories.adapter_config import read_adapter_config

    tenant_id, _fallback = _resolve_tenant_id_and_fallback_adapter(tenant)
    return adapter_context_of(tenant, read_adapter_config(tenant_id))


def adapter_context_of(tenant: TenantLike, config_row: DBAdapterConfig | None) -> AdapterContext:
    """The context *config_row* gives *tenant*: the row's ``adapter_type``, else ``tenant.ad_server``.

    The one selection rule, for :func:`resolve_adapter_context`, which reads the row, and for
    ``build_adapter``, whose caller read it inside its own unit of work.
    """
    tenant_id, selected_adapter = _resolve_tenant_id_and_fallback_adapter(tenant)
    logger.info(f"[ADAPTER_SELECT] Initial selected_adapter from tenant.ad_server: {selected_adapter}")
    if config_row and config_row.adapter_type:
        selected_adapter = config_row.adapter_type
        logger.info(f"[ADAPTER_SELECT] Using AdapterConfig.adapter_type: {selected_adapter}")
    return AdapterContext(tenant=tenant, adapter_type=selected_adapter or "mock", tenant_id=tenant_id)


def get_adapter_class_for_tenant(tenant: TenantLike) -> type[AdServerAdapter]:
    """Resolve the ad-server adapter CLASS for a tenant, without a Principal.

    For read-only capability/discovery paths (e.g. get_adcp_capabilities) that
    only need adapter-level CLASS attributes (default_channels,
    get_targeting_capabilities) and must work identically for anonymous and
    authenticated callers per AdCP INV-4 (capabilities describe the seller,
    not the caller). Deliberately bypasses ``Adapter.__init__`` — Kevel and
    TritonDigital unconditionally require a principal-bound config in
    ``__init__`` and would crash for a synthetic/tenant-only Principal.

    Raises when the tenant's mock-adapter ``test_behavior["unavailable"]``
    fault-injection flag is set (salesagent-689e) — deliberately pinned here,
    not in ``resolve_tenant_adapter_type()``, because that function also backs
    ``get_adapter()``/the real media-buy path for the same tenant; raising
    there would leak the fault onto ``create_media_buy`` during an e2e run.

    Args:
        tenant: Tenant context (dict or ORM model).
    """
    from src.adapters import get_adapter_class

    return get_adapter_class(resolve_adapter_context(tenant).adapter_type)


def adapter_served_creative_formats(tenant_id: str) -> list[Format]:
    """Collect each configured adapter class’s tenant-local catalogue once for discovery and sync."""
    from src.adapters import get_adapter_class
    from src.core.database.repositories.uow import read_configured_adapter_keys

    adapter_classes = dict.fromkeys(get_adapter_class(key) for key in read_configured_adapter_keys(tenant_id))
    return [fmt for adapter_class in adapter_classes for fmt in adapter_class.creative_formats(tenant_id)]


def decode_connection_config(
    adapter_key: str, config_document: Mapping[str, object] | None, legacy_values: Mapping[str, object]
) -> tuple[str, ConnectionConfig]:
    """Reexport the registry decoder used by caller-owned connection repositories."""
    from src.adapters import decode_connection_config as decode

    return decode(adapter_key, config_document, legacy_values)


def get_adapter(
    identity: ResolvedIdentity,
    connection: AdServerConnection,
    *,
    simulation_reports: Mapping[str, AdapterGetMediaBuyDeliveryResponse] | None = None,
) -> AdServerAdapter[ProductConfig]:
    """Build the connection with detached seller facts. No database callback escapes the caller."""
    from src.adapters import get_adapter as construct_adapter

    return construct_adapter(
        identity, connection, simulation_source=simulation_reports.get if simulation_reports is not None else None
    )
