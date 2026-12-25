"""Unified identity type for transport-agnostic business logic.

ResolvedIdentity is created at each transport boundary (MCP, A2A, REST) and
passed to _impl functions instead of transport-specific Context types.

This eliminates isinstance checks and auth extraction inside business logic.
"""

import logging
from collections.abc import Callable, Mapping
from enum import StrEnum
from functools import partial
from typing import Literal, overload

from adcp.types import AccountReference, AccountReferenceById
from pydantic import BaseModel, ConfigDict, InstanceOf

from src.core.schemas import Principal
from src.core.schemas.account import Account
from src.core.signing.capture import HttpExchange, SignatureSubject
from src.core.tenant_context import TenantContext

logger = logging.getLogger(__name__)


class TransportProtocol(StrEnum):
    """The transports a buyer can arrive on. THE declaration of what a transport is.

    A ``StrEnum``, so a call site cannot spell a transport as a bare string, and so a stored
    ``protocol`` column, an audit row and a wire payload all read the same value.
    ``tests/harness/transport.py``'s ``Transport`` takes its three core values from here; it adds
    the ``E2E_*`` members, which are test dispatch paths and not protocols a buyer can speak.

    It is a LABEL, never a decision. Nothing in ``src/`` branches on it, and it has exactly ONE
    consumer: scoping an observability record, so an operator reading the activity feed can see
    which surface a request arrived on. A response shape that varied by transport would be the
    thing this whole seam exists to prevent, so if a reader for this field is ever proposed,
    that is the question to ask first.
    """

    MCP = "mcp"
    A2A = "a2a"
    REST = "rest"


class PublicIdentity(BaseModel):
    """Whoever reached a PUBLIC tool: a resolved caller, or nobody. The TENANT is always there.

    The resolver builds one for a registry row that does not require a credential
    (``get_products``, ``list_creative_formats``, ``get_adcp_capabilities``). A presented
    credential that resolves fills ``principal``; an absent one leaves it ``None``, and the
    tool branches on that itself. A presented credential that does NOT resolve never reaches
    the tool: the resolver refuses it with AUTH_INVALID on every row, public or protected.
    A protected tool never sees this type: it takes :class:`ResolvedIdentity`, whose
    ``principal`` is not optional either.

    Only the CALLER can be absent. ``tenant`` is required on this type, so no application
    path holds an undefined tenant: a request naming no seller this deployment serves is
    refused CONFIGURATION_ERROR before any identity is built (``_addressed_tenant``), and
    ``identity_of`` refuses a stored id whose tenant does not load. That asymmetry is the
    design: an anonymous buyer is a real caller of a public tool, a sellerless request is
    not a request.

    Immutable after creation; the identity does not change during request processing.
    """

    # ``extra="forbid"`` so a caller still passing ``principal_id=`` or ``tenant_id=`` fails at
    # construction instead of silently building an anonymous identity: both are derived.
    model_config = ConfigDict(frozen=True, extra="forbid")

    # Both fields are ``InstanceOf``: an identity is BUILT from the resolved types, never
    # from a dict. Pydantic would otherwise coerce ``{"tenant_id": "d"}`` into a
    # TenantContext -- ``strict=True`` does not refuse a dict for a nested model -- so
    # ``InstanceOf`` is what makes a dict fail validation at construction.
    #
    # The principal the credential resolved to, built once from the row the lookup
    # selected. None for the anonymous caller.
    principal: InstanceOf[Principal] | None = None
    # The tenant the request names, its row loaded by the resolver. ONE type, never a dict.
    #
    # REQUIRED. There is no path in the application with an undefined tenant: each of the
    # three construction sites resolves one or raises CONFIGURATION_ERROR first
    # (``_addressed_tenant`` for a request, the explicit refusal in ``identity_of`` for
    # stored-id work). An optional here would make every reader check for a ``None`` that
    # cannot arrive; mypy refuses the construction instead.
    tenant: InstanceOf[TenantContext]
    # No ``protocol`` field: the transport is a label the boundary holds for its own
    # observability record (``invoke_tool``'s parameter), and nothing reads it off the
    # identity. A field with no reader on an identity built for stored-id work
    # (``identity_of``) could only claim a transport that never carried the request.
    #
    # No account either: an account is resolved for an authenticated caller only, so it
    # is a field of ``ResolvedIdentity``. Tenant-level billing policy (BR-RULE-059) and
    # account approval mode (BR-RULE-060) are NOT fields on the identity — they live on
    # identity.tenant (TenantContext).

    @property
    def principal_id(self) -> str | None:
        return self.principal.principal_id if self.principal is not None else None

    @property
    def tenant_id(self) -> str:
        return self.tenant.tenant_id

    @property
    def in_sandbox(self) -> bool:
        """Whether the account the request named is a sandbox account. THE one sandbox predicate.

        media-buy/advanced-topics/sandbox.mdx: "Sandbox is account-level, not per-request.
        Once a request references a sandbox account, the entire request is treated as
        sandbox", and "Sandbox mode is determined solely by the account reference". So the
        adapter selection (``get_adapter``) and every response's ``sandbox`` flag read this
        one answer, and cannot disagree. This type carries no account, so it is False here;
        :class:`ResolvedIdentity` answers from the account it carries.
        """
        return False

    @property
    def sandbox_echo(self) -> Literal[True] | None:
        """The ``sandbox`` value a success response carries: True for a sandbox account, else omitted.

        sandbox.mdx: sellers "SHOULD include `sandbox: true` in success responses when
        processing a sandbox account request". Never False: the field only ever confirms
        sandbox mode, so a production account's response simply has none.
        """
        return True if self.in_sandbox else None

    def replay_scope(self) -> tuple[str, str, str | None] | None:
        """``(tenant_id, principal_id, account_id)`` the idempotency cache keys on, or None.

        An ANONYMOUS caller has no scope to be cached under. Only the principal can be
        absent -- the tenant is always resolved -- so that is the one question asked.
        Polymorphic rather than an ``isinstance`` at the boundary: the type that knows what
        it carries answers.
        """
        if self.principal is None:
            return None
        return self.tenant.tenant_id, self.principal.principal_id, None


class ResolvedIdentity(PublicIdentity):
    """The AUTHENTICATED caller of a protected tool. Principal and tenant are not optional.

    The type carries the boundary's decision. ``_resolve_identity`` refuses a missing
    credential (AUTH_MISSING) and a rejected one (AUTH_INVALID) before it can build this,
    so an implementation annotated ``identity: ResolvedIdentity`` reads
    ``identity.principal`` and ``identity.tenant`` directly: there is no ``None`` to check
    and no helper to call. The registry DERIVES a tool's credential policy from that
    annotation (``ToolSpec.requires_credential``), so the declaration and the guarantee are
    one thing. ``identity_of`` builds the same type from stored ids for server-initiated
    work.

    ``account`` is the account the REQUEST named, resolved by the resolver for this
    principal (``AccountRepository.find``): per request, never remembered on the
    principal, because one credential may access many accounts (core/account-ref.json).
    None when the request named none; a tool whose DTO requires an account takes
    :class:`AccountIdentity` instead and never sees the None.
    """

    # ``tenant`` is not redeclared: it is already required on the parent, so a redeclaration
    # would only restate it. ``principal`` is the one this type narrows.
    principal: InstanceOf[Principal]
    account: InstanceOf[Account] | None = None

    @property
    def principal_id(self) -> str:
        return self.principal.principal_id

    @property
    def in_sandbox(self) -> bool:
        # The column is nullable with a FALSE default, and ``COALESCE(sandbox, false)`` is its
        # natural-key spelling (models.py), so NULL and False are one answer.
        return self.account is not None and bool(self.account.sandbox)

    @property
    def account_id(self) -> str | None:
        """The account the request named, or None when it named none."""
        return self.account.account_id if self.account is not None else None

    def replay_scope(self) -> tuple[str, str, str | None]:
        return self.tenant_id, self.principal_id, self.account_id


class AccountIdentity(ResolvedIdentity):
    """The authenticated caller of a tool whose request REQUIRES an account.

    ``create_media_buy``, ``update_media_buy`` and ``sync_creatives`` declare ``account``
    required on their DTOs, so the resolver has resolved one by the time they run and the
    field is not optional here. The registry checks the pairing at load: an implementation
    annotated with this type whose DTO does not require ``account`` is refused.
    """

    account: InstanceOf[Account]


from src.core.http_utils import get_header_case_insensitive as _get_header_case_insensitive


def _extract_auth_token(headers: Mapping[str, str]) -> str | None:
    """The Bearer value in ``Authorization``, or None when nothing was presented.

    ``Authorization: Bearer`` only. The ``x-adcp-auth`` alias is NOT accepted: pinned 3.1.1
    L2/authentication.mdx:71 says the credential MUST be carried in ``Authorization`` and
    that sellers MUST NOT require non-canonical aliases, and :153 says the alias is not
    recognized on the A2A surface at all. Accepting it was explicitly optional, so
    declining to is the compliant end state.

    A caller sending only the alias therefore presents nothing, which is the right reading:
    a protected tool answers AUTH_MISSING (nothing was presented to reject), never
    AUTH_INVALID.
    """
    authorization = _get_header_case_insensitive(headers, "Authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


def _carries_signature(exchange: HttpExchange | None) -> bool:
    """Whether this request presented an RFC 9421 signature at all.

    Read off the CAPTURED header LIST rather than any mapping view of it, so that this test
    and the checklist's own see the same lines — one definition, on the capture
    (:meth:`~src.core.signing.capture.HttpExchange.presents_signature`).
    """
    return exchange is not None and exchange.presents_signature()


def _signature_credential(
    subject: SignatureSubject | None,
    *,
    headers: Mapping[str, str],
    tenant: TenantContext,
    principal: Principal | None,
) -> Principal | None:
    """Read the request's RFC 9421 signature, and return the caller after it.

    The caller *principal* unchanged when the request presented no signature or already
    resolved one from its bearer; the principal the signature ESTABLISHES when it did not.
    Raises ``AdCPRequestSignatureError`` when the verifier refuses.

    The verifier is handed a lookup bound to this tenant: the counterparty the tenant
    onboarded the request's keyid for (security.mdx L1323-L1325). It verifies the
    signature against that counterparty's keys and returns the counterparty only when the
    signature verified, so the principal a signature establishes is the one whose keys
    verified it (L1452), identified once.

    ONLY when the bearer resolved none. A request carrying both credentials is answered on
    its bearer, so a signature can never silently re-identify an authenticated caller as
    somebody else.
    """
    from src.core.auth_utils import get_principal_by_signing_keyid
    from src.core.signing.verifier import verify_inbound_signature

    if subject is None:
        return principal
    verified = verify_inbound_signature(
        subject,
        headers=headers,
        tenant=tenant,
        principal=principal,
        signer_by_keyid=partial(get_principal_by_signing_keyid, tenant_id=tenant.tenant_id),
    )
    return principal if principal is not None else verified


def _detect_tenant(headers: Mapping[str, str], *, signed: bool) -> str | None:
    """The tenant_id this request NAMES, or ``None``. NO row is loaded.

    Identification only. The token check is scoped by tenant_id, so which tenant cannot be
    deferred; the row is loaded once by ``TenantContext.load`` after the tenant is known.

    TWO WAYS IN, and a request that uses neither names no seller:

    1. ``Host`` -> ``tenants.virtual_host``. What a deployment resolves by, and what every
       proxy in front of this app already forwards verbatim.
    2. ``x-adcp-tenant`` -> the tenant_id, LITERALLY. For a caller addressing a tenant
       explicitly rather than by the host it is served at: the test suites, the CLI, a
       support tool. Unverified — an id naming no tenant fails at the principal lookup that
       is scoped by it.

    A *signed* request has the first way in only. security.mdx L1172-1174: a verifier "MUST
    NOT attribute identity, authorization, account selection, resource access, or task
    ownership on the basis of ... unsigned ... routing metadata". The header is not a
    covered component, and the keyid lookup and the posture are both scoped by the tenant,
    so a party holding an undelivered signed request could point it at any other tenant
    that onboarded the same keyid. The ``Host`` is covered, through ``@authority``. Signed
    means the request carries ``Signature`` or ``Signature-Input``, with or without a
    bearer (``HttpExchange.presents_signature``, the one definition).

    TWO means two, and a second spelling of either is not a redundancy: two readers of one
    fact disagree, and then one request resolves to two different tenants depending on which
    one asked. A proxy that has to rewrite the host does it BEFORE the app, so that what
    arrives here is the ``Host``.

    ``None`` means the request names no seller, and nothing downstream carries that state:
    the sole caller, ``_addressed_tenant``, turns it into CONFIGURATION_ERROR, which the
    pinned enum classifies ``terminal`` (BR-UC-010 T-UC-010-ext-a grades it). A protected
    tool presenting no credential is refused AUTH_MISSING one step earlier, before detection
    runs at all. Identification is the whole job here; answering with a tenant the request
    never named would be worse than refusing.

    Nothing in the pinned spec asks for any of this — a request is addressed to an agent's
    URL, and the mapping from that to a tenant is the seller's own business — so these two
    ways in are ours to choose, and two is the whole set.
    """
    from src.core.config_loader import tenant_id_for

    host = _get_header_case_insensitive(headers, "host") or ""
    tenant_id = tenant_id_for(virtual_host=host) if host else None

    if not tenant_id and not signed:
        tenant_id = _get_header_case_insensitive(headers, "x-adcp-tenant")

    return tenant_id


def _load_account(account_ref: AccountReference, tenant_id: str, principal: Principal) -> Account:
    """The account *account_ref* names for *principal*, as the schema object the identity carries.

    The resolver's fourth database read (after the tenant id, the tenant row and the
    principal row). It runs only for an authenticated caller -- the boundary requires a
    valid token whenever a request names an account -- so the access-scoped lookup in
    ``AccountRepository.find`` never sees an anonymous principal (#1417).
    """
    from src.core.database.repositories.account_lookup import find_account
    from src.core.database.repositories.account_serialization import account_from_row
    from src.core.database.repositories.uow import AccountUoW

    with AccountUoW(tenant_id) as uow:
        assert uow.accounts is not None
        return account_from_row(find_account(uow.accounts, account_ref, principal))


@overload
def _resolve_identity(
    headers: Mapping[str, str],
    *,
    require_valid_token: Literal[True],
    account_ref: AccountReference | None = None,
    credential_required_for: Callable[[TenantContext], bool] | None = None,
    signature_subject: SignatureSubject | None = None,
) -> ResolvedIdentity: ...


@overload
def _resolve_identity(
    headers: Mapping[str, str],
    *,
    require_valid_token: Literal[False],
    account_ref: AccountReference | None = None,
    credential_required_for: Callable[[TenantContext], bool] | None = None,
    signature_subject: SignatureSubject | None = None,
) -> PublicIdentity: ...


@overload
def _resolve_identity(
    headers: Mapping[str, str],
    *,
    require_valid_token: bool,
    account_ref: AccountReference | None = None,
    credential_required_for: Callable[[TenantContext], bool] | None = None,
    signature_subject: SignatureSubject | None = None,
) -> ResolvedIdentity | PublicIdentity: ...


def _resolve_identity(
    headers: Mapping[str, str],
    *,
    require_valid_token: bool,
    account_ref: AccountReference | None = None,
    credential_required_for: Callable[[TenantContext], bool] | None = None,
    signature_subject: SignatureSubject | None = None,
) -> ResolvedIdentity | PublicIdentity:
    """Resolve identity from request headers. PRIVATE to the boundary.

    Returns a :class:`ResolvedIdentity` when ``require_valid_token`` is True -- it has
    refused a missing or rejected credential by then, so principal and tenant are both
    present -- and a :class:`PublicIdentity` otherwise, whose principal may be ``None``.
    The overloads make that static: the boundary computes the flag from the row (the
    implementation's identity annotation, or the request naming an account -- a claim
    that needs a credential) and consumes the matching type with no ``isinstance``.

    ``credential_required_for`` is the row's tenant-dependent policy
    (``ToolSpec.requires_credential``), asked once the tenant row is loaded: a seller whose
    ``brand_manifest_policy`` is ``require_auth`` makes ``get_products``, a public tool,
    need a caller (BR-UC-001 INV-1). The refusal is minted HERE, the one minting site; the
    tool then receives a :class:`ResolvedIdentity`, which is a :class:`PublicIdentity`, with
    no branch of its own.

    When the request names an account (``account_ref``), it is resolved HERE, for the
    principal, so the identity is built once with the account inside (an
    :class:`AccountIdentity`). No identity is copied or amended afterwards.

    The leading underscore is the design, not a style choice. This is the ONE identity
    resolution in the tree and ``src/core/tools/_boundary.invoke_tool`` is its only caller;
    a transport that wanted to resolve its own has no public name to reach for.
    ``ruff-boundary.toml`` bans importing it outside the boundary, so the privacy is enforced
    at lint time rather than by convention.

    It reads the headers ONCE and does everything identity-shaped: the Bearer value, the
    RFC 9421 signature, the tenant, and the principal. No parameter accepts a pre-parsed
    token, so a second reader of the headers has nothing to feed into this one.

    TWO KINDS OF CREDENTIAL, ONE READER. A signature is a credential, so it is read here
    and nowhere else — #1291's verifier used to be a fourth ASGI middleware that read the
    ``Signature`` headers, resolved its own tenant and its own principal, and SENT its own
    401, which is precisely what "no middleware decides auth" forbids. What made that shape
    necessary was that no single place held the tenant, the caller and the request's name at
    once; this function is that place, so the verifier becomes a call it makes
    (:func:`src.core.signing.verifier.verify_inbound_signature`) with what it has already
    resolved. The duplicated tenant lookup that shape needed is deleted, not ported.

    Args:
        headers: The request headers, as the transport's framework exposes them.
        require_valid_token: The TOOL's declaration (``ToolSpec.requires_credential()``).
            If True, a missing credential raises. If False, a missing credential resolves
            anonymously (discovery). A PRESENTED credential that does not resolve raises
            either way.
        signature_subject: What the boundary knows about the request that the signature
            covers — the operation, whether the payload registers webhook credentials, and
            the captured HTTP message. ``None`` means no transport captured one, which the
            verifier reads as "this request presented no signature", because it did not.

    Returns:
        ResolvedIdentity with all fields resolved

    Raises:
        AdCPAuthRequiredError: No credential was presented and require_valid_token=True
            (AUTH_MISSING).
        AdCPAuthenticationError: A credential was presented and did not resolve
            (AUTH_INVALID), on every row: the pinned enum's MUST names no task.
        AdCPRequestSignatureError: A signature was required, malformed or refused. It
            carries the SPECIFIC taxonomy code, which survives into the envelope and is what
            ``AuthChallengeResponder`` reads to write ``WWW-Authenticate: Signature
            error="<code>"`` — graded byte-for-byte by the pinned compliance vectors.

    POSTCONDITION, relied on by every caller: when ``require_valid_token`` is True this
    either returns an identity with a resolved ``principal_id`` or raises. Callers do not
    need their own "no token" or "no principal" guards.

    Both errors are typed only. Rendering them as HTTP -- 401 and a ``WWW-Authenticate``
    challenge -- is the transport's job, in its own framework's terms.
    """
    # Import here to avoid a circular dependency: it reaches the database, which reaches the
    # helpers package, which imports this module for ``PublicIdentity``.
    from src.core.auth_utils import get_principal_from_token

    # Step 0: WHICH headers. The transport handed over a mapping of its own making, and the
    # three of them are three different types that answer a repeated header line three
    # different ways -- Starlette ``Headers`` first-wins, FastMCP's ``get_http_headers`` dict
    # last-wins, the A2A builder's ``dict(request.headers)`` first-wins. One identical HTTP
    # message therefore presented a different bearer, a different tenant hint and a different
    # signature depending on the surface it arrived on, and nothing anywhere chose that.
    #
    # Whenever the request WAS captured, the captured lines are the authority and every
    # reader below shares one derivation (``HttpExchange.headers``, RFC 9110 §5.3). A
    # transport that captured nothing -- an in-process invocation, MCP outside an HTTP
    # request -- has no lines to be the authority, and what it passed stands.
    exchange = signature_subject.exchange if signature_subject is not None else None
    if exchange is not None:
        headers = exchange.headers()

    # Step 1: the Bearer value, parsed here and nowhere else.
    auth_token = _extract_auth_token(headers)
    # ...and whether the OTHER kind of credential is present. A signature that resolves to a
    # counterparty establishes that principal (step 4b), so an absent bearer is not yet an
    # absent credential and step 2 must not refuse on it alone.
    presented_signature = _carries_signature(exchange)

    # Step 2: the seller this request addresses, identified from the host and loaded. The
    # tenant comes first because a principal is a row in a tenant: a credential is only ever
    # verified inside the tenant the request reached, never looked up across tenants.
    #
    # IT ALSO COMES BEFORE EVERY REFUSAL, which is the ordering the composition rule forces.
    # security.mdx :1268 makes ``request_signature_required`` the answer an
    # UNAUTHENTICATED caller earns on a ``required_for`` operation, and "unauthenticated" is
    # defined at :1224 to include a caller presenting a bearer this seller does not accept.
    # Whether the operation is in that bucket is SELLER data, so it cannot be known before the
    # tenant row is read. ``negative/001`` and ``negative/027`` of the pinned conformance
    # corpus grade it: both are answered on the bearer, with the checklist never run, when a
    # refusal precedes the lookup.
    #
    # It RAISES rather than returning None -- a request naming no seller this deployment
    # serves gets CONFIGURATION_ERROR -- so every step below has a tenant, and none of them
    # checks for one. That refusal is the same whether or not the request carried a bearer or
    # a signature: a deployment that cannot tell which seller a request is for has nothing to
    # verify a credential against.
    #
    # The cost is a tenant lookup for an anonymous caller. A seller that enforces signing
    # never had that saving available: the posture has to be read to answer the request.
    #
    # A SIGNED request names its tenant by the Host alone, never by ``x-adcp-tenant``: the
    # header is unsigned routing metadata, and the tenant scopes both the keyid lookup and
    # the posture (``_detect_tenant``).
    tenant = _addressed_tenant(headers, signed=presented_signature)

    # Step 3: the SELLER's policy. A public tool's row does not require a credential, but
    # the tenant it addresses may (brand_manifest_policy "require_auth" on get_products,
    # BR-UC-001 INV-1). The policy is seller data, so it can only be asked once the tenant
    # is loaded; the answer is the same AUTH_MISSING the row-level check mints above.
    if not require_valid_token and credential_required_for is not None:
        require_valid_token = credential_required_for(tenant)

    # Step 4: the token to its principal, inside that tenant.
    #
    # Resolved, NOT yet refused on. ``bearer_rejected`` is latched here rather than re-read
    # after step 4b, because a signature may establish a principal below and the AUTH_INVALID
    # question is about the BEARER alone.
    principal: Principal | None = None
    if auth_token:
        principal = get_principal_from_token(auth_token, tenant.tenant_id)
    bearer_rejected = bool(auth_token) and principal is None

    # Step 4b: the OTHER credential, and the one place the composition rule is decided for a
    # caller the bearer did not resolve. Both of its inputs are now present and neither was
    # available to the ASGI middleware this replaces: the tenant row carries the posture to
    # enforce, and whether a principal resolved is the third term of the spec's three-way AND
    # ("...AND the caller presents no other credential the verifier accepts", :1224).
    #
    # BEFORE the two bearer refusals below, and that is the whole of the fix the conformance
    # corpus forced. A request with no acceptable credential on a ``required_for`` operation
    # owes the buyer ``request_signature_required``; refusing it on the bearer first answers
    # AUTH_MISSING (nothing presented) or AUTH_INVALID (a bearer this seller does not accept),
    # both of which :1224 explicitly folds into "unauthenticated" rather than treating as the
    # answer. A seller declaring no posture is unaffected: ``verify_inbound_signature`` reads
    # an inert ``UNSUPPORTED_POSTURE``, refuses nothing, and the refusals below run exactly as
    # they did.
    #
    # What has NOT changed is that a signature cannot launder a rejected bearer. The verifier
    # may refuse here and it may establish a counterparty, but ``bearer_rejected`` is still
    # terminal immediately afterwards, so a caller presenting a bad token plus a good
    # signature is answered AUTH_INVALID exactly as before.
    principal = _signature_credential(signature_subject, headers=headers, tenant=tenant, principal=principal)

    # Presented, and not a principal of the tenant addressed: AUTH_INVALID, on EVERY row.
    # The pinned enum (3.1/enums/error-code.json, AUTH_INVALID) keys the MUST on one thing --
    # "an `Authorization` header was present but verification failed" -- and names no task.
    # The public-task carve-out in compliance/3.1.1/universal/security.yaml is "return 200
    # WITHOUT credentials by design": it covers the absent credential, which the check above
    # lets through, and says nothing about a presented one. A public tool used to take a
    # rejected credential as absent and serve the caller anonymously; the storyboard's own
    # narrative calls an agent that 200s a bad credential one that "is ignoring credentials
    # entirely".
    if bearer_rejected:
        from src.core.exceptions import AdCPAuthenticationError

        raise AdCPAuthenticationError()

    # NO credential presented, on a surface that requires one.
    #
    # AUTH_MISSING, not AUTH_INVALID: the v3.1.1 enum keys the split on whether a credential
    # was PRESENTED. Nothing was. A credential that is presented and fails to resolve is
    # AUTH_INVALID, raised just above.
    #
    # One check rather than the two this used to be (the row's declaration, then the seller's
    # policy): ``require_valid_token`` now carries both by the time it is read.
    #
    # ``require_valid_token`` is the TOOL's declaration, derived by
    # ``ToolSpec.requires_credential()``, travelling down from the boundary and never a
    # transport's own opinion. A discovery tool passes False and
    # still resolves anonymously. It is here so that all transports get it, MCP included --
    # MCP had none, carried a principal-less identity into the tool, and _impl code grew its
    # own AdCPAuthRequiredError raises to compensate.
    #
    # This function raises TYPED errors and knows nothing about HTTP. Turning AUTH_MISSING
    # into a 401 with a challenge is ``AuthChallengeResponder``'s job, done on a finished
    # body. An earlier attempt had this function reach forward to the ASGI response instead;
    # it could not work, because MCP sends its response status before the tool is dispatched.
    #
    # ``not presented_signature`` is the amendment #1291 makes to this check, and it is the
    # whole of it: a signed request HAS presented a credential, so refusing it here for a
    # missing bearer would answer AUTH_MISSING to a caller that presented one. Step 4b has
    # already either established a principal from it or refused with its own code.
    if require_valid_token and not auth_token and not presented_signature:
        from src.core.exceptions import AdCPAuthRequiredError

        raise AdCPAuthRequiredError()

    # A public tool takes whoever arrived: a resolved caller, or -- with nothing presented
    # -- nobody.
    if not require_valid_token:
        return PublicIdentity(principal=principal, tenant=tenant)

    # A protected row: the checks above refused an absent credential and a rejected one. A
    # caller that presented ONLY a signature reached here with both of those satisfied, so
    # this is the one place the postcondition can still fail -- the signature verified but
    # named nobody this seller onboarded, which is a credential that did not resolve. Same
    # answer as a token that did not: AUTH_INVALID.
    if principal is None:
        from src.core.exceptions import AdCPAuthenticationError

        raise AdCPAuthenticationError()

    if account_ref is None:
        return ResolvedIdentity(principal=principal, tenant=tenant)
    return AccountIdentity(
        principal=principal, tenant=tenant, account=_load_account(account_ref, tenant.tenant_id, principal)
    )


def identity_of(tenant_id: str, media_buy_id: str) -> AccountIdentity:
    """Resolution from a stored buy's owner, for server-initiated work. Not for requests.

    A request is resolved by ``_resolve_identity``: the host names the tenant and the
    token names the principal inside it. Some work on a stored buy runs with no request at
    all -- executing it after a human approved it, pushing a creative the seller approved, the
    operations page's metrics, the scheduled delivery report -- and acts on behalf of the
    buy's owner, ON THE BUY'S ACCOUNT. The buy *media_buy_id* carries the same facts the
    request path derives, so this is the same resolution with those ids as its input: read
    the owner off the buy, load the tenant, load the principal inside it, and load the account
    through the same access-checked lookup a request goes through. It lives here because this
    module is the one place an identity is constructed. A buy whose tenant or principal is
    missing is broken seller data, not an authentication outcome.

    The buy is named by its id, so no caller reads a buy only to learn its owner. Called ONCE,
    where such a run starts, with no unit of work open: the owner is read in a unit that closes
    before the tenant, principal and account are loaded in sessions of their own (#1644).

    Raises:
        AdCPMediaBuyNotFoundError: The tenant holds no buy *media_buy_id*.
        AdCPConfigurationError: The buy's tenant or principal does not load.
    """
    from src.core.auth_utils import get_principal_by_id
    from src.core.database.repositories import MediaBuyUoW
    from src.core.errors.details import EntityRefDetails
    from src.core.exceptions import AdCPConfigurationError, AdCPMediaBuyNotFoundError

    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None
        buy = uow.media_buys.get_by_id(media_buy_id)
        if buy is None:
            raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id))
        principal_id, account_id = buy.principal_id, buy.account_id

    tenant = TenantContext.load(tenant_id)
    if tenant is None:
        raise AdCPConfigurationError()
    principal = get_principal_by_id(tenant_id, principal_id)
    if principal is None:
        raise AdCPConfigurationError()
    # The ARM, not a wrapper: the pinned SDK's AccountReference IS the two-arm union.
    account_ref = AccountReferenceById(account_id=account_id)
    return AccountIdentity(principal=principal, tenant=tenant, account=_load_account(account_ref, tenant_id, principal))


def seller_identity(tenant_id: str) -> PublicIdentity:
    """The seller acting for itself, with no buyer: for work no buyer asked for.

    Operator work (inventory and orders sync, the advertiser list, the reporting jobs) reaches
    the tenant's ad server for no buyer (docs/design/ad-server-boundary.md, "Work outside a
    request"). Its identity carries the tenant and no principal, so an adapter built for it
    reads no buyer's registration and refuses an operation that needs one; it names no
    account, so it is never a sandbox. It lives here because this module is the one place an
    identity is constructed.

    Raises:
        AdCPConfigurationError: The tenant does not load.
    """
    from src.core.exceptions import AdCPConfigurationError

    tenant = TenantContext.load(tenant_id)
    if tenant is None:
        raise AdCPConfigurationError()
    return PublicIdentity(principal=None, tenant=tenant)


def _addressed_tenant(headers: Mapping[str, str], *, signed: bool) -> TenantContext:
    """The seller this request addresses, or a refusal.

    There are two ways to say which seller a request is for -- the ``Host`` the seller
    declares it is served at, and an explicit ``x-adcp-tenant`` -- and a *signed* request
    has only the first (``_detect_tenant``). A request that does
    neither, or that names something this deployment does not serve, is not a request with
    a missing field: there is no seller to apply any rule of, including the rule that would
    reject it. So it is refused here, at the point the question is asked, with the code the
    pinned enum gives a seller-side deployment fault -- ``CONFIGURATION_ERROR``, which that
    enum classifies ``terminal``: the buyer has no lever, and MUST NOT auto-retry.

    What the request named travels in ``internal_detail`` -- the server's record -- and not
    in the wire envelope. ``details.rejected_value`` is defined by ``core/error.json`` as
    "the offending value the buyer supplied", and putting a buyer-supplied value inside an
    envelope whose recovery says the buyer has no lever makes the envelope argue with
    itself; the pinned error-handling text additionally gives this code no ``details``
    shape. The operator still gets the host or tenant that reached a deployment serving
    neither, which is who the value was ever for.
    """
    from src.core.exceptions import AdCPTenantUndefinedError

    tenant_id = _detect_tenant(headers, signed=signed)
    tenant = TenantContext.load(tenant_id) if tenant_id else None
    if tenant is None:
        host = _get_header_case_insensitive(headers, "host")
        header = _get_header_case_insensitive(headers, "x-adcp-tenant")
        # Raised FROM the LookupError, not handed to ``internal_detail``: the boundary logs
        # ``exc_info=error``, which formats the error's ``__cause__`` chain, and an attribute
        # is not in that chain -- so the attribute form writes the host nowhere at all. The
        # operator needs the address that was dialled; the buyer must not be told it back.
        if signed:
            reason = (
                f"signed request named host {host!r}, which no tenant is served at; "
                f"its x-adcp-tenant {header!r} is not read for a signed request"
            )
        else:
            reason = f"request named {header or host!r}; this deployment serves no tenant at it"
        raise AdCPTenantUndefinedError() from LookupError(reason)
    return tenant


def public_identity_for(headers: Mapping[str, str]) -> PublicIdentity:
    """The tenant a request names, with no caller. For a root endpoint outside ``serve``.

    The third sanctioned entry into this module's one resolution, after
    ``_resolve_identity`` (a tool request) and ``identity_of`` (server-initiated work).
    It exists for the A2A agent card, served at the one ROOT path ``AGENT_CARD_PATH``
    declares -- ``/.well-known/agent-card.json``, which A2A fixes (§8.2, §14.3). The card
    answers before any AdCP exchange, and therefore cannot be a
    registry row: it carries no AdCP envelope, and a row for it would advertise itself as
    a skill on the card it serves. What it does need is the same answer to "which tenant
    is this request for" that every tool gets -- so it asks here rather than deriving one
    of its own.

    A derivation of its own would disagree with this one. A request may name its tenant by
    ``x-adcp-tenant`` alone -- a storyboard run does, because a token only verifies inside a
    tenant -- so a card reading the ``Host`` by itself describes a different seller than
    every tool call on the same request, and the agent disagrees with itself about its own
    identity. ``ruff-boundary.toml`` names this disease on ``_detect_tenant``: "a caller
    that detects its own tenant is a second tenant resolver, and the two WILL disagree".

    NO CREDENTIAL IS READ, and that is deliberate rather than a simplification.
    ``_resolve_identity`` raises ``AUTH_INVALID`` for a credential that was presented and
    rejected, even where none is required. Routed through it, a client holding a stale
    token would be answered 401 by the card -- the one document that tells it which
    version to speak and where to send a request, i.e. how to authenticate at all. So
    discovery stays anonymous: the returned identity's ``principal`` is always ``None``,
    and a caller wanting the principal too is making a tool call and goes through
    ``serve``.

    A request naming no tenant this deployment serves is REFUSED, by the same
    ``_addressed_tenant`` every tool goes through: the caller gets CONFIGURATION_ERROR
    rather than a card describing nobody.
    """
    return PublicIdentity(principal=None, tenant=_addressed_tenant(headers, signed=False))
