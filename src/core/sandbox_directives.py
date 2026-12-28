"""Sandbox directives: what ``comply_test_controller`` asks the next ``get_products`` call to do.

AdCP ``comply-test-controller.mdx`` defines two scenarios that shape a LATER tool call rather
than seed state. ``force_get_products_arm`` registers "a one-shot directive for the caller's
sandbox account": the next brief-mode ``get_products`` returns the submitted task envelope or
the structured rejection (``get_products_async.yaml``, ``get_products_rejected.yaml``).
``force_upstream_unavailable`` marks an upstream unreachable, so ``get_products`` answers from
"cache" with a ``STALE_RESPONSE`` advisory in ``errors[]`` (``stale-response-advisory.yaml``).
``seed_creative_format`` holds a format the account's ``list_creative_formats`` lists ("the
seller MUST expose the seeded format_id in list_creative_formats responses",
``pagination-integrity-creative-formats.yaml``).

The controller writes here, and each tool reads here through one seam: ``get_products``
through :meth:`SandboxDirectives.take_get_products`, ``list_creative_formats`` through
:meth:`SandboxDirectives.seeded_creative_formats`. Production cannot be affected:

* **Written only by the controller.** :data:`SANDBOX_DIRECTIVES`' writers (the ``force_*`` methods
  and ``seed_creative_format``) are called from ``src/compliance_testing`` alone
  (``.ast-grep/rules/sandbox-directives-written-only-by-the-controller.yml``), a package
  release images do not contain.
* **Scoped to one sandbox account.** A directive is keyed on ``(tenant, principal, account)``,
  and the writer refuses an identity whose account is not sandbox. The one exception is an
  outage registered by a bare ``{sandbox: true}`` assertion (``force_upstream_unavailable``
  has no account in its spec signature): it is keyed on ``(tenant, principal)``, and still
  applied only to a call whose resolved account is one of that principal's sandbox accounts.
* **Never acted on for a live account.** Each reader checks ``identity.in_sandbox`` (the one
  sandbox predicate, ``ResolvedIdentity.in_sandbox``) FIRST and returns nothing for anything
  else, so a directive stored under a live account's key is never read.
* **Free when absent.** For a live or anonymous caller each read is that one attribute check,
  with no lock, no database read and no I/O.
* **One-shot, and expiring.** Taking a directive removes it, and one not taken within
  :data:`DIRECTIVE_TTL_SECONDS` is discarded. A seeded format is listed (not consumed) until
  the same TTL passes.

Process memory, not a table: every storyboard that uses these scenarios registers the
directive and makes the call it shapes within one run, against one server process
(``scripts/run_server.py`` runs a single uvicorn worker), so nothing has to outlive the
process. A deployment running several workers would need shared storage here.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from adcp.types import BuyingMode

from src.core.database.repositories.uow import WorkflowUoW
from src.core.errors.codes import ErrorCode
from src.core.errors.details import StaleResponseDetails, StaleUpstream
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
from src.core.webhooks.registration import accept_push_notification_config

#: How long a registered directive waits for the call it shapes before it is discarded.
DIRECTIVE_TTL_SECONDS = 15 * 60

#: The cache age a forced outage reports when the controller names none.
DEFAULT_CACHE_AGE_SECONDS = 300

#: The tool ``force_upstream_unavailable`` can mark; the stale-cache answer is get_products'.
GET_PRODUCTS = "get_products"

#: The modes a forced arm shapes: brief, and a request naming no mode.
_BRIEF_MODES: frozenset[BuyingMode | None] = frozenset({BuyingMode.brief, None})

#: The modes get_products answers rather than refuses, so an outage can apply to them.
_SERVED_MODES: frozenset[BuyingMode | None] = frozenset({BuyingMode.brief, BuyingMode.wholesale, None})

#: The ``request_data`` key a forced task records its sandbox account under, so the controller
#: can tell a previous run's task for this account from another account's.
FORCED_TASK_ACCOUNT_KEY = "sandbox_account_id"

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
                cache_age_seconds=self.cache_age_seconds,
                upstream=StaleUpstream(name=self.upstream_name) if self.upstream_name else None,
            ),
            source=LibraryErrorSource.producer,
        )
        response.errors = [*(response.errors or []), advisory]
        return response


@dataclass(frozen=True)
class SeededFormat:
    """``seed_creative_format``: the format ``list_creative_formats`` lists, and the fixture it came from."""

    format: Format
    fixture: Mapping[str, Any]
    storyboard: str | None = None


class TaskIdReserved(ValueError):
    """Another sandbox account's pending submitted arm already names this ``task_id``."""


GetProductsArm = SubmittedArm | RejectedArm
GetProductsDirective = SubmittedArm | RejectedArm | UpstreamOutage

#: ``(tenant_id, principal_id, account_id)``: the sandbox account and the caller holding it.
_AccountKey = tuple[str, str, str]


#: ``(tenant_id, principal_id)``: a caller, for a directive registered with no account.
_CallerKey = tuple[str, str]


def _caller_key(identity: ResolvedIdentity) -> _CallerKey:
    return identity.tenant_id, identity.principal_id


def _account_key(identity: ResolvedIdentity) -> _AccountKey:
    assert identity.account is not None  # in_sandbox is True only with an account
    return identity.tenant_id, identity.principal_id, identity.account.account_id


class SandboxDirectives:
    """The directives registered for sandbox accounts in this process.

    *clock* is the monotonic clock expiry is measured on, injectable so a test can move it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._arms: dict[_AccountKey, tuple[GetProductsArm, float]] = {}
        self._outages: dict[tuple[_AccountKey, str], tuple[UpstreamOutage, float]] = {}
        self._formats: dict[_AccountKey, dict[str, tuple[SeededFormat, float]]] = {}
        self._caller_outages: dict[tuple[_CallerKey, str], tuple[UpstreamOutage, float]] = {}

    def force_get_products_arm(self, account: ResolvedIdentity, arm: GetProductsArm) -> None:
        """Register *arm* for *account*'s next brief-mode get_products, replacing any pending one.

        A submitted arm reserves its ``task_id``: :class:`TaskIdReserved` when another
        account's unexpired submitted arm already names it, because the second task could
        never be stored under the same primary key. Replacing or expiring an arm releases it.
        """
        key = _sandbox_key(account)
        now = self._clock()
        with self._lock:
            if isinstance(arm, SubmittedArm) and any(
                other_key != key and isinstance(other, SubmittedArm) and other.task_id == arm.task_id
                for other_key, (other, expires) in self._arms.items()
                if expires >= now
            ):
                raise TaskIdReserved(arm.task_id)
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
            self._caller_outages[(_caller_key(caller), tool)] = (outage, self._clock() + DIRECTIVE_TTL_SECONDS)

    def enter_format_scope(self, account: ResolvedIdentity, storyboard: str | None) -> None:
        """Retire only this account's formats on its next named storyboard."""
        if storyboard is None:
            return
        key = _sandbox_key(account)
        with self._lock:
            self._live_formats(key, self._clock(), storyboard)

    def seed_creative_format(self, account: ResolvedIdentity, seeded: SeededFormat) -> SeededFormat | None:
        """Hold *seeded* for *account*'s ``list_creative_formats``, unless a different fixture holds its id.

        Returns the unexpired format already held under the same ``format_id``, or None. When
        that one came from a different fixture it is kept and *seeded* is not stored, so the
        caller can refuse the re-seed (comply-test-controller.mdx, "Seeding semantics and
        ordering": an equivalent re-seed succeeds, a diverging one is ``INVALID_PARAMS``). A
        seeded format is listed until it expires; a read does not consume it.
        """
        key = _sandbox_key(account)
        format_id = seeded.format.format_id.id
        now = self._clock()
        with self._lock:
            # Scope selection and the divergence check share the same lock.
            held = self._live_formats(key, now, seeded.storyboard)
            entry = held.get(format_id)
            previous = entry[0] if entry is not None else None
            if previous is None or previous.fixture == seeded.fixture:
                if seeded.storyboard is None and held:
                    # A step with no correlation id stays in the current scope.
                    seeded = SeededFormat(seeded.format, seeded.fixture, next(iter(held.values()))[0].storyboard)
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
        key = _account_key(identity)
        now = self._clock()
        with self._lock:
            return [seeded.format for seeded, _ in self._live_formats(key, now).values()]

    def _live_formats(
        self, key: _AccountKey, now: float, storyboard: str | None = None
    ) -> dict[str, tuple[SeededFormat, float]]:
        """*key*'s unexpired seeded formats, after dropping the expired ones (and an emptied account) from the store.

        Called with the lock held. Pruning on every access is what bounds the store to what the
        TTL lets live, however many distinct formats a long-running sandbox server is sent.
        """
        held = {
            format_id: entry
            for format_id, entry in self._formats.get(key, {}).items()
            if entry[1] >= now and (storyboard is None or entry[0].storyboard == storyboard)
        }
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
        key = _account_key(identity)
        now = self._clock()
        with self._lock:
            if req.buying_mode in _BRIEF_MODES and (arm := _take(self._arms, key, now)) is not None:
                return arm
            if req.buying_mode in _SERVED_MODES:
                outage = _take(self._outages, (key, GET_PRODUCTS), now)
                return outage or _take(self._caller_outages, (_caller_key(identity), GET_PRODUCTS), now)
            return None


def _sandbox_key(account: ResolvedIdentity) -> _AccountKey:
    """*account*'s key, or ``ValueError`` when its account is not sandbox: a live account holds no directive."""
    if not account.in_sandbox:
        raise ValueError("sandbox directives are registered only for a sandbox account")
    return _account_key(account)


def _take[K, V](store: dict[K, tuple[V, float]], key: K, now: float) -> V | None:
    """Remove and return *key*'s directive if it has not expired."""
    entry = store.pop(key, None)
    if entry is None or entry[1] < now:
        return None
    return entry[0]


def _open_submitted_task(req: GetProductsRequest, identity: ResolvedIdentity, task_id: str) -> None:
    """Persist the get_products task *task_id*, owned by the caller, for the task tools to report.

    A workflow step under a context of the caller's principal, which is how ``get_task_status``
    and ``list_tasks`` scope a task. ``pending`` reads as the spec's ``submitted``. Its
    ``request_data`` is the request as sent, ``account`` reference included (what
    ``force_task_completion`` resolves the task's account from), plus the resolved sandbox
    account id under :data:`FORCED_TASK_ACCOUNT_KEY`. A
    ``push_notification_config`` passes the registration gate every protocol surface uses and
    is stashed where the completion webhook reads it, as ``create_media_buy`` stores its own.
    """
    assert identity.account is not None  # a directive is only ever taken for a sandbox account
    metadata: dict[str, object] = {FORCED_TASK_ACCOUNT_KEY: identity.account.account_id}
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
        context = uow.workflows.create_context(principal_id=identity.principal_id)
        uow.workflows.create_step(
            persistent_context=context,
            step_id=task_id,
            step_type="tool_call",
            owner="system",
            status="pending",
            tool_name=GET_PRODUCTS,
            request_data=req,
            request_metadata=metadata,
        )


#: The directives of this process. ``get_products`` reads it through :meth:`SandboxDirectives.take_get_products`.
SANDBOX_DIRECTIVES = SandboxDirectives()
