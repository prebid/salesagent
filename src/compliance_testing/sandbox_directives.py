"""Sandbox-only discovery directives. The registry installs this wrapper only in opted-in builds."""

from __future__ import annotations

import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from adcp.types import BuyingMode
from adcp.types.domains.error_details.stale_response import Upstream as StaleUpstream

from src.core.database.repositories.uow import WorkflowUoW
from src.core.errors.codes import ErrorCode
from src.core.errors.details import StaleResponseDetails
from src.core.resolved_identity import PublicIdentity, ResolvedIdentity
from src.core.schemas import (
    Error,
    Format,
    GetProductsRejected,
    GetProductsRequest,
    GetProductsResponse,
    GetProductsResult,
    GetProductsSubmitted,
    LibraryErrorSource,
)
from src.core.schemas.notification import PushNotificationConfig
from src.core.tools.products import _SERVED_BUYING_MODES
from src.core.webhooks.registration import accept_push_notification_config

#: How long a registered directive waits for the call it shapes before it is discarded.
DIRECTIVE_TTL_SECONDS = 15 * 60

#: The cache age a forced outage reports when the controller names none.
DEFAULT_CACHE_AGE_SECONDS = 300

#: The tool ``force_upstream_unavailable`` can mark; the stale-cache answer is get_products'.
GET_PRODUCTS = "get_products"

#: The modes a forced arm shapes: brief, and a request naming no mode.
_BRIEF_MODES: frozenset[BuyingMode | None] = frozenset({BuyingMode.brief, None})

Discover = Callable[[GetProductsRequest, PublicIdentity], Awaitable[GetProductsResponse]]


@dataclass(frozen=True)
class SubmittedArm:
    """``force_get_products_arm`` with ``arm: submitted``: queue the next brief as task *task_id*."""

    task_id: str
    message: str | None = None

    async def answer(
        self, req: GetProductsRequest, identity: ResolvedIdentity, discover: Discover
    ) -> GetProductsResult:
        """The submitted envelope, after opening the task ``get_task_status`` and ``list_tasks`` report."""
        _open_submitted_task(req, identity, self.task_id)
        return GetProductsSubmitted(task_id=self.task_id, message=self.message)


@dataclass(frozen=True)
class RejectedArm:
    """``force_get_products_arm`` with ``arm: rejected``: decline the next brief with *reason*."""

    reason: str
    suggestions: tuple[str, ...] | None = None

    async def answer(
        self, req: GetProductsRequest, identity: ResolvedIdentity, discover: Discover
    ) -> GetProductsResult:
        """``GetProductsRejected``: no products, proposals or errors, transport success kept."""
        return GetProductsRejected(reason=self.reason, suggestions=list(self.suggestions) if self.suggestions else None)


@dataclass(frozen=True)
class UpstreamOutage:
    """``force_upstream_unavailable`` for ``get_products``: serve the catalog as a stale cache hit."""

    upstream_name: str | None
    cache_age_seconds: int

    async def answer(
        self, req: GetProductsRequest, identity: ResolvedIdentity, discover: Discover
    ) -> GetProductsResult:
        """The products, plus one ``STALE_RESPONSE`` advisory when there are any.

        ``enums/error-code.json`` STALE_RESPONSE: sellers "MUST emit STALE_RESPONSE ONLY when
        the response payload is non-empty", it "rides in ``errors[]`` on the payload", and
        ``error.field`` SHOULD be ``products`` for get_products.
        """
        response = await discover(req, identity)
        if not response.products:
            return response
        advisory = Error.of(  # structural-guard: forced STALE_RESPONSE advisory on a populated success
            ErrorCode.STALE_RESPONSE,
            field="products",
            details=StaleResponseDetails(
                served_from_cache=True,
                cache_age_seconds=self.cache_age_seconds,
                upstream=StaleUpstream(name=self.upstream_name) if self.upstream_name else None,
            ),
            source=LibraryErrorSource.producer,
        )
        response.errors = [*(response.errors or []), advisory]
        return response


GetProductsArm = SubmittedArm | RejectedArm
GetProductsDirective = SubmittedArm | RejectedArm | UpstreamOutage

#: ``(tenant_id, principal_id, account_id)``: the sandbox account and the caller holding it.
_AccountKey = tuple[str, str, str | None]


class SandboxDirectives:
    """The directives registered for sandbox accounts in this process.

    *clock* is the monotonic clock expiry is measured on, injectable so a test can move it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._formats: dict[_AccountKey, dict[str, tuple[Format, float]]] = {}
        self._clock = clock
        self._lock = threading.Lock()
        self._arms: dict[_AccountKey, tuple[GetProductsArm, float]] = {}
        self._outages: dict[tuple[_AccountKey, str], tuple[UpstreamOutage, float]] = {}

    def force_get_products_arm(self, account: ResolvedIdentity, arm: GetProductsArm) -> None:
        """Register *arm* for *account*'s next brief-mode get_products, replacing any pending one."""
        key = _sandbox_key(account)
        now = self._clock()
        with self._lock:
            self._arms[key] = (arm, now + DIRECTIVE_TTL_SECONDS)

    def force_upstream_unavailable(self, account: ResolvedIdentity, tool: str, outage: UpstreamOutage) -> None:
        """Mark *tool*'s upstream unavailable for *account*'s next call to it."""
        key = _sandbox_key(account)
        with self._lock:
            self._outages[(key, tool)] = (outage, self._clock() + DIRECTIVE_TTL_SECONDS)

    def force_upstream_unavailable_for_caller(
        self, caller: ResolvedIdentity, tool: str, outage: UpstreamOutage
    ) -> None:
        """Mark *tool*'s upstream unavailable for the next call from any of *caller*'s sandbox accounts.

        For a bare ``{sandbox: true}`` assertion on ``force_upstream_unavailable``, whose spec
        signature carries no account: the controller's gate admitted it because the caller
        holds a sandbox account. Keyed on ``(tenant, principal)``; :meth:`take_get_products`
        acts on it only for a call whose resolved account is sandbox, so never for the same
        principal's live account, an account-less call, or another principal.
        """
        with self._lock:
            self._outages[((caller.tenant_id, caller.principal_id, None), tool)] = (
                outage,
                self._clock() + DIRECTIVE_TTL_SECONDS,
            )

    def seed_creative_format(self, account: ResolvedIdentity, seeded: Format) -> Format | None:
        """Hold *seeded* for *account*'s ``list_creative_formats``, unless a different fixture holds its id.

        Returns the unexpired format already held under the same ``format_id``, or None. When
        that one came from a different fixture it is kept and *seeded* is not stored, so the
        caller can refuse the re-seed (comply-test-controller.mdx, "Seeding semantics and
        ordering": an equivalent re-seed succeeds, a diverging one is ``INVALID_PARAMS``). A
        seeded format is listed until it expires; a read does not consume it.
        """
        key = _sandbox_key(account)
        format_id = seeded.format_id.id
        now = self._clock()
        with self._lock:
            held = self._live_formats(key, now)
            entry = held.get(format_id)
            previous = entry[0] if entry is not None else None
            if previous is None or previous == seeded:
                held[format_id] = (seeded, now + DIRECTIVE_TTL_SECONDS)
                self._formats[key] = held
        return previous

    def seeded_creative_formats(self, identity: PublicIdentity) -> list[Format]:
        """THE SEAM ``list_creative_formats`` reads: the formats seeded for this caller's sandbox account.

        Empty for every caller whose account is not sandbox, decided before anything else is
        read, as :meth:`take_get_products` decides.
        """
        if not identity.in_sandbox:
            return []
        assert isinstance(identity, ResolvedIdentity)  # in_sandbox is True only on a resolved account
        key = identity.replay_scope()
        now = self._clock()
        with self._lock:
            return [seeded for seeded, _ in self._live_formats(key, now).values()]

    def _live_formats(self, key: _AccountKey, now: float) -> dict[str, tuple[Format, float]]:
        """*key*'s unexpired seeded formats, after dropping the expired ones (and an emptied account) from the store.

        Called with the lock held. Pruning on every access is what bounds the store to what the
        TTL lets live, however many distinct formats a long-running sandbox server is sent.
        """
        held = {format_id: entry for format_id, entry in self._formats.get(key, {}).items() if entry[1] >= now}
        if held:
            self._formats[key] = held
        else:
            self._formats.pop(key, None)
        return held

    def take_get_products(self, req: GetProductsRequest, identity: PublicIdentity) -> GetProductsDirective | None:
        """THE SEAM ``get_products`` reads: the directive this call consumes, or ``None``.

        ``None`` for every caller whose account is not sandbox, decided before anything else
        is read. A forced arm applies to a brief-mode call only (get_products_async.yaml: "A
        buying_mode='wholesale' request is feed access and MUST NOT consume this directive"),
        and wins over an outage, which applies to any mode get_products serves. An outage
        registered for this account wins over one registered for the caller's principal. A mode it
        refuses (``refine``) consumes nothing, so its refusal is unchanged and the directive
        stays pending.
        """
        if not identity.in_sandbox:
            return None
        assert isinstance(identity, ResolvedIdentity)  # in_sandbox is True only on a resolved account
        key = identity.replay_scope()
        now = self._clock()
        with self._lock:
            if req.buying_mode in _BRIEF_MODES and (arm := _take(self._arms, key, now)) is not None:
                return arm
            if req.buying_mode is None or req.buying_mode in _SERVED_BUYING_MODES:
                outage = _take(self._outages, (key, GET_PRODUCTS), now)
                return outage or _take(
                    self._outages, ((identity.tenant_id, identity.principal_id, None), GET_PRODUCTS), now
                )
            return None


def _sandbox_key(account: ResolvedIdentity) -> _AccountKey:
    """*account*'s key, or ``ValueError`` when its account is not sandbox: a live account holds no directive."""
    if not account.in_sandbox:
        raise ValueError("sandbox directives are registered only for a sandbox account")
    return account.replay_scope()


def _take[K, V](store: dict[K, tuple[V, float]], key: K, now: float) -> V | None:
    """Remove and return *key*'s directive if it has not expired."""
    entry = store.pop(key, None)
    if entry is None or entry[1] < now:
        return None
    return entry[0]


def _open_submitted_task(req: GetProductsRequest, identity: ResolvedIdentity, task_id: str) -> None:
    """Persist the get_products task *task_id*, owned by the caller, for the task tools to report.

    The context owns the public task id and resolved account. The workflow keeps its internal key.
    """
    assert identity.account is not None  # a directive is only ever taken for a sandbox account
    metadata: dict[str, object] = {}
    if req.push_notification_config:
        # get_products' DTO carries the SDK's block; the gate takes the local subtype every
        # registration site names, adopted from the instance.
        registration = accept_push_notification_config(
            PushNotificationConfig.model_validate(req.push_notification_config, from_attributes=True),
            field_prefix="push_notification_config",
        )
        metadata["push_notification_config"] = registration.to_stash()
    with WorkflowUoW(identity.tenant_id) as uow:
        assert uow.workflows is not None
        context = uow.workflows.new_task_context(
            principal_id=identity.principal_id,
            account_id=identity.account.account_id,
            task_id=task_id,
            tool_name=GET_PRODUCTS,
        )
        uow.workflows.create_step(
            persistent_context=context,
            object_mappings=[{"object_type": "task", "object_id": context.context_id, "action": GET_PRODUCTS}]
            if req.push_notification_config
            else None,
            step_type="tool_call",
            owner="system",
            status="pending",
            tool_name=GET_PRODUCTS,
            request_data=req,
            request_metadata=metadata,
        )


#: The directives of this process. ``get_products`` reads it through :meth:`SandboxDirectives.take_get_products`.
SANDBOX_DIRECTIVES = SandboxDirectives()


def wrap_get_products(
    discover: Discover,
) -> Callable[[GetProductsRequest, PublicIdentity], Awaitable[GetProductsResult]]:
    """Install sandbox directives around the discovery implementation supplied by the registry."""

    async def controller_get_products_impl(req: GetProductsRequest, identity: PublicIdentity) -> GetProductsResult:
        directive = SANDBOX_DIRECTIVES.take_get_products(req, identity)
        if directive is None:
            return await discover(req, identity)
        assert isinstance(identity, ResolvedIdentity)
        return await directive.answer(req, identity, discover)

    return controller_get_products_impl
