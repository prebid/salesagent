"""Order approval: the one rule for asking an ad server to approve an order, and the background approval.

An ad server may not be able to approve an order yet (GAM forecasts its line items first). This
service asks again while it cannot, in the background after a booking, and notifies the buyer
via webhook when the approval completes or fails.
"""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from src.adapters.base import ApprovalAttempt
from src.core.adapter_factory import SELLER_REFUSALS, Adapter, adapter_id_of, get_adapter, seller_refusal
from src.core.database.database_session import get_db_session
from src.core.database.models import SyncJob
from src.core.database.repositories.uow import ProductUoW
from src.core.errors.details import ProductRefDetails
from src.core.exceptions import AdCPProductNotFoundError
from src.core.operator_errors import safe_error_message
from src.core.resolved_identity import ResolvedIdentity
from src.core.security.webhook_egress import deliver_webhook
from src.core.signing.outbound import delivery_signer_for_tenant
from src.core.thread_registry import ThreadRegistry
from src.core.webhook_validator import webhook_url_for_log
from src.core.webhooks.delivery import WebhookDeliveryOutcome
from src.services.sync_jobs import record_sync_failure

logger = logging.getLogger(__name__)

# Global registry of running approval threads. ThreadRegistry reaps dead
# threads on every read — same defensive cleanup as the sync registry
# (production memory-leak triage #5).
_active_approvals = ThreadRegistry()

# The parallel stop-signal dict, the same dual-dict shape delivery_simulator.py
# and gam/managers/reporting.py already use and that ThreadRegistry's own
# docstring sanctions. Without it the registry could observe a thread but never
# stop one: the retry path below sleeps 2**attempt behind HTTP POSTs that time
# out after 10 s, so a started approval outlived the request that began it by
# tens of seconds. Measured (#2056): a thread from one unit test called sleep(1)
# and sleep(2) inside two OTHER tests ~1500 tests later, landing in their mocks
# because src/core/webhook_delivery.py imports `time` and patching
# src.core.webhook_delivery.time.sleep replaces it process-wide.
_stop_signals: dict[str, threading.Event] = {}
_stop_signals_lock = threading.Lock()  # Protects _stop_signals iteration


def _on_approval_reaped(approval_id: str) -> None:
    """Drop the parallel _stop_signals entry when a dead approval is reaped.

    Lock-free by design, exactly as delivery_simulator._on_simulation_reaped is:
    ``dict.pop`` is atomic under the GIL, and the reap path runs
    registry-lock -> here while the accessors take _stop_signals_lock ->
    registry. Taking the lock here would invert that order and risk an ABBA
    deadlock.
    """
    _stop_signals.pop(approval_id, None)


_active_approvals.add_reap_callback(_on_approval_reaped)


def get_approval_stop_signal(approval_id: str) -> threading.Event | None:
    """The stop signal for a running approval, or None if it is not running."""
    with _stop_signals_lock:
        return _stop_signals.get(approval_id)


def cancel_order_approval(approval_id: str) -> bool:
    """Ask a running approval thread to stop; True if one was signalled.

    Cooperative: it sets the Event the worker's interruptible sleep waits on, so
    the thread stops at its next sleep boundary rather than being killed. Join
    it with ``_active_approvals.get(approval_id)`` when the caller needs the
    thread actually finished.
    """
    signal = get_approval_stop_signal(approval_id)
    if signal is None:
        return False
    signal.set()
    return True


#: How many times, and how far apart, the background approval asks an ad server that could not
#: approve a booked order yet: about two minutes.
BACKGROUND_APPROVAL_ATTEMPTS = 12
BACKGROUND_APPROVAL_INTERVAL_SECONDS = 10

#: How many times, and how far apart, the seller's approval of a held buy asks: GAM can take up to
#: ten minutes to forecast an order's line items.
SELLER_APPROVAL_ATTEMPTS = 40
SELLER_APPROVAL_INTERVAL_SECONDS = 15


def approve_until_ready(
    adapter: Adapter,
    order_id: str,
    *,
    max_attempts: int,
    poll_interval_seconds: int,
    on_attempt: Callable[[int], None] = lambda attempt: None,
) -> tuple[ApprovalAttempt, int]:
    """Ask *adapter* to approve *order_id*, again while it answers NOT_YET.

    At most *max_attempts* times, *poll_interval_seconds* apart. The one approval rule: an
    adapter's ``approve_order`` asks its ad server once and says whether it approved, cannot
    yet, or refused; NOT_YET is asked again, and APPROVED or REFUSED ends it. *on_attempt* is
    called with each attempt's number before it is made.

    Returns:
        The last attempt's answer and its number: APPROVED, REFUSED, or NOT_YET when the
        *max_attempts* ran out.

    Raises:
        Whatever the adapter's ``approve_order`` raises, at once: it is not asked again.
    """
    attempt = 1
    while True:
        on_attempt(attempt)
        answer = adapter.approve_order(order_id)
        if answer is not ApprovalAttempt.NOT_YET or attempt == max_attempts:
            return answer, attempt
        logger.info(f"Order {order_id} cannot be approved yet, asking again in {poll_interval_seconds}s")
        time.sleep(poll_interval_seconds)
        attempt += 1


def approve_on_booking(
    adapter: Adapter,
    order_id: str,
    *,
    product_id: str | None,
    webhook_url: str | None,
    refuse_buy: Callable[[], object],
) -> None:
    """Ask *adapter* once to approve the order it just booked, and in the background while it cannot yet.

    Called by ``create_media_buy`` once the buy is stored, after an adapter that approves orders
    (``supports_order_approval``) booked *order_id* for the buyer it acts for. The background
    approval starts only when the ad server answers NOT_YET. A refusal is not asked again:
    *refuse_buy* records it on the stored buy first, so a buyer who reads the buy sees it with or
    without a webhook. Then it is recorded as a failed approval job and the buyer is told by
    webhook, through the one writer of a failed approval (:func:`_mark_approval_failed`), as the
    background approval does when it gives up.

    Args:
        adapter: The adapter that booked the order, acting for the buyer
        order_id: The order it booked, which is also the media buy id it answered
        product_id: The product of the buy's first package, whose adapter approves it in the background
        webhook_url: Where the buyer is told how the background approval ended, if anywhere
        refuse_buy: Records on the stored buy that the ad server refused its order
    """
    logger.info(f"Attempting to approve order {order_id} once on booking")
    try:
        answer = adapter.approve_order(order_id)
        if answer is ApprovalAttempt.APPROVED:
            logger.info(f"Approved order {order_id}")
            return
        assert isinstance(adapter.identity, ResolvedIdentity), "an order is booked for a buyer"
        identity = adapter.identity
        if answer is ApprovalAttempt.REFUSED:
            logger.error(f"The ad server refused to approve order {order_id}; recording the failed approval")
            refuse_buy()
            approval_id = _record_approval_job(
                order_id,
                order_id,  # The adapter answers the order id as the media buy id
                identity,
                adapter_id=adapter_id_of(adapter.settings),
                webhook_url=webhook_url,
                attempts=1,
                max_attempts=1,
            )
            _mark_approval_failed(
                approval_id, _refused_message(1, 1), webhook_url, identity.tenant_id, identity.principal_id, order_id
            )
            return
        logger.info(f"Order {order_id} cannot be approved yet - starting background approval task")
        assert product_id is not None, "a booked package names its product"
        try:
            approval_id = start_order_approval_background(
                order_id=order_id,
                media_buy_id=order_id,  # The adapter answers the order id as the media buy id
                identity=identity,
                product_id=product_id,
                adapter_id=adapter_id_of(adapter.settings),
                webhook_url=webhook_url,
            )
            logger.info(f"Started background approval polling (job: {approval_id})")
        except ValueError as e:
            logger.error(f"Failed to start background approval: {e}")
    except Exception as approval_error:
        # Non-fatal: the order and its line items were created
        logger.warning(f"Could not approve order {order_id}: {approval_error}")


def start_order_approval_background(
    order_id: str,
    media_buy_id: str,
    identity: ResolvedIdentity,
    *,
    product_id: str,
    adapter_id: str,
    webhook_url: str | None = None,
) -> str:
    """Start background order approval polling: :data:`BACKGROUND_APPROVAL_ATTEMPTS` asks,
    :data:`BACKGROUND_APPROVAL_INTERVAL_SECONDS` apart, read when it starts.

    Args:
        order_id: The ad server's order to approve
        media_buy_id: Associated media buy ID
        identity: The buyer the order was booked for, as its request resolved it: the approval
            runs as it, and its principal's webhook registration authenticates the notification
        product_id: A product of the order, whose adapter approves it
        adapter_id: The id of the adapter that booked the order, recorded on the job
        webhook_url: Optional webhook URL to notify on completion

    Returns:
        approval_id: The approval job ID for tracking progress

    Raises:
        ValueError: If an approval is already running for this order
    """
    max_attempts, poll_interval_seconds = BACKGROUND_APPROVAL_ATTEMPTS, BACKGROUND_APPROVAL_INTERVAL_SECONDS
    # Check if approval already running
    with get_db_session() as db:
        stmt = select(SyncJob).where(
            SyncJob.sync_type == "order_approval",
            SyncJob.status == "running",
        )
        existing_approvals = db.scalars(stmt).all()

        # Check if any existing approval is for this order
        for approval in existing_approvals:
            if approval.progress and approval.progress.get("order_id") == order_id:
                raise ValueError(f"Approval already running for order {order_id}: {approval.sync_id}")

    approval_id = _record_approval_job(
        order_id,
        media_buy_id,
        identity,
        adapter_id=adapter_id,
        webhook_url=webhook_url,
        attempts=0,
        max_attempts=max_attempts,
    )

    # Reserve the stop signal BEFORE starting the thread, so a cancel racing the
    # start still lands: the worker reads the signal, and a caller that cancels
    # between add() and the worker's first sleep finds an Event already there.
    # Never call into the registry while holding this lock — the registry has its
    # own, and the reap callback re-enters _stop_signals (ABBA avoidance).
    with _stop_signals_lock:
        _stop_signals[approval_id] = threading.Event()

    # Start background thread
    thread = threading.Thread(
        target=_run_approval_thread,
        args=(
            approval_id,
            order_id,
            media_buy_id,
            identity,
            product_id,
            webhook_url,
            max_attempts,
            poll_interval_seconds,
        ),
        daemon=True,
        name=f"approval-{approval_id}",
    )

    _active_approvals.add(approval_id, thread)

    thread.start()
    logger.info(f"Started background approval polling thread: {approval_id}")

    return approval_id


def _record_approval_job(
    order_id: str,
    media_buy_id: str,
    identity: ResolvedIdentity,
    *,
    adapter_id: str,
    webhook_url: str | None,
    attempts: int,
    max_attempts: int,
) -> str:
    """Record a running ``order_approval`` job for *order_id*, committed, and answer its id.

    The one record of an approval: the background approval updates it as it asks, and
    :func:`_mark_approval_failed` or :func:`_mark_approval_complete` ends it.
    """
    from src.core.database.repositories.sync_job import SyncJobRepository

    approval_id = f"approval_{order_id}_{int(datetime.now(UTC).timestamp())}"
    with get_db_session() as db:
        SyncJobRepository(db, identity.tenant_id).create(
            approval_id,
            "order_approval",
            adapter_type=adapter_id,
            status="running",
            triggered_by="order_creation",
            triggered_by_id=media_buy_id,
            progress={
                "order_id": order_id,
                "media_buy_id": media_buy_id,
                "principal_id": identity.principal_id,
                "webhook_url": webhook_url,
                "attempts": attempts,
                "max_attempts": max_attempts,
                "phase": "Starting approval polling",
            },
        )
        db.commit()
    return approval_id


def _refused_message(attempts: int, max_attempts: int) -> str:
    """What a failed approval job and the buyer's webhook say when the ad server refused the order."""
    return f"The ad server refused to approve the order (attempt {attempts} of {max_attempts})."


def _approving_adapter(identity: ResolvedIdentity, product_id: str) -> Adapter:
    """The adapter that serves *product_id*, acting for *identity*: the one that approves its order.

    Raises:
        TenantNotConfiguredError: The product's connection is refused.
        AdCPProductNotFoundError: The seller no longer holds the product.
    """
    with ProductUoW(identity.tenant_id) as uow:
        assert uow.products is not None
        product = uow.products.get_by_id(product_id)
        if product is None:
            raise AdCPProductNotFoundError(details=ProductRefDetails(product_id=product_id))
        return get_adapter(identity, product)


def _run_approval_thread(
    approval_id: str,
    order_id: str,
    media_buy_id: str,
    identity: ResolvedIdentity,
    product_id: str,
    webhook_url: str | None,
    max_attempts: int,
    poll_interval_seconds: int,
):
    """Run the actual approval polling in a background thread.

    Runs in a separate thread and asks the order's adapter to approve it, *max_attempts* times
    *poll_interval_seconds* apart while it cannot yet (:func:`approve_until_ready`). Updates the
    SyncJob record as it progresses.
    """
    tenant_id, principal_id = identity.tenant_id, identity.principal_id
    try:
        logger.info(f"[{approval_id}] Starting order approval polling for order {order_id}")

        try:
            adapter = _approving_adapter(identity, product_id)
        except (*SELLER_REFUSALS, AdCPProductNotFoundError) as error:
            message = error.message if isinstance(error, AdCPProductNotFoundError) else seller_refusal(error).MESSAGE
            _mark_approval_failed(approval_id, message, webhook_url, tenant_id, principal_id, media_buy_id)
            return

        def record_attempt(attempt: int) -> None:
            _update_approval_progress(
                approval_id, {"attempts": attempt, "phase": f"Approval attempt {attempt}/{max_attempts}"}
            )
            logger.info(f"[{approval_id}] Approval attempt {attempt}/{max_attempts} for order {order_id}")

        try:
            answer, attempts = approve_until_ready(
                adapter,
                order_id,
                max_attempts=max_attempts,
                poll_interval_seconds=poll_interval_seconds,
                on_attempt=record_attempt,
            )
        except Exception as e:
            # The stored message and the buyer's webhook carry fixed text and a log reference,
            # never the ad server's text.
            _mark_approval_failed(
                approval_id,
                safe_error_message(e, "Order approval failed with a non-retryable error"),
                webhook_url,
                tenant_id,
                principal_id,
                media_buy_id,
            )
            return

        if answer is ApprovalAttempt.REFUSED:
            _mark_approval_failed(
                approval_id,
                _refused_message(attempts, max_attempts),
                webhook_url,
                tenant_id,
                principal_id,
                media_buy_id,
            )
            return
        if answer is ApprovalAttempt.NOT_YET:
            error_msg = (
                f"The ad server could not approve the order yet after {attempts} attempts; "
                "it may approve it once it is ready."
            )
            _mark_approval_failed(approval_id, error_msg, webhook_url, tenant_id, principal_id, media_buy_id)
            return

        _mark_approval_complete(
            approval_id,
            {
                "order_id": order_id,
                "media_buy_id": media_buy_id,
                "attempts": attempts,
                "duration_seconds": attempts * poll_interval_seconds,
            },
            webhook_url,
            tenant_id,
            principal_id,
            media_buy_id,
        )
        logger.info(f"[{approval_id}] Order {order_id} approved after {attempts} attempts")

    except Exception as e:
        _mark_approval_failed(
            approval_id,
            safe_error_message(e, f"Order approval polling failed for {approval_id}"),
            webhook_url,
            tenant_id,
            principal_id,
            media_buy_id,
        )

    finally:
        # Remove from active approvals
        _active_approvals.remove(approval_id)


def _update_approval_progress(approval_id: str, progress_data: dict[str, Any]):
    """Update approval job progress in database."""
    try:
        with get_db_session() as db:
            stmt = select(SyncJob).where(SyncJob.sync_id == approval_id)
            approval_job = db.scalars(stmt).first()
            if approval_job:
                # Merge with existing progress
                if approval_job.progress:
                    approval_job.progress.update(progress_data)
                else:
                    approval_job.progress = progress_data
                db.commit()
    except Exception as e:
        logger.warning(f"Failed to update approval progress: {e}")


def _mark_approval_complete(
    approval_id: str,
    summary: dict[str, Any],
    webhook_url: str | None,
    tenant_id: str,
    principal_id: str,
    media_buy_id: str,
):
    """Mark approval as completed and send webhook notification."""
    from src.core.database.repositories.sync_job import SyncJobRepository

    try:
        with get_db_session() as db:
            SyncJobRepository(db, tenant_id).mark_completed(approval_id, summary or None)
            db.commit()

        # Send webhook notification
        if webhook_url:
            _send_approval_webhook(
                webhook_url=webhook_url,
                tenant_id=tenant_id,
                principal_id=principal_id,
                media_buy_id=media_buy_id,
                status="approved",
                message="Order approved successfully",
                order_id=summary.get("order_id"),
                attempts=summary.get("attempts"),
                stop_signal=get_approval_stop_signal(approval_id),
            )

    except Exception as e:
        logger.error(f"Failed to mark approval complete: {e}")


def _mark_approval_failed(
    approval_id: str,
    error_message: str,
    webhook_url: str | None,
    tenant_id: str,
    principal_id: str,
    media_buy_id: str,
):
    """Mark approval as failed and send webhook notification."""
    try:
        # The progress is read inside the unit that records the failure: once it commits,
        # the row is expired, and reading it after raised DetachedInstanceError, which the
        # ``except`` below swallowed, so the buyer was never told the order had failed
        # (salesagent-98t2, reproduced by tests/integration/test_order_approval_webhook_signing.py).
        progress = record_sync_failure(tenant_id, approval_id, error_message)
        order_id: str | None = progress.get("order_id")
        attempts: int | None = progress.get("attempts")

        # Send webhook notification
        if webhook_url:
            _send_approval_webhook(
                webhook_url=webhook_url,
                tenant_id=tenant_id,
                principal_id=principal_id,
                media_buy_id=media_buy_id,
                status="failed",
                message=error_message,
                order_id=order_id,
                attempts=attempts,
                stop_signal=get_approval_stop_signal(approval_id),
            )

    except Exception as e:
        logger.error(f"Failed to mark approval failed: {e}")


def _lookup_approval_webhook_auth(
    tenant_id: str, principal_id: str, webhook_url: str
) -> tuple[str | None, str | None, str | None]:
    """Resolve ``(scheme, credentials, validation_token)`` for this webhook URL.

    The lookup goes through :class:`PushNotificationConfigRepository` rather than
    a hand-written ``select`` here, so the (tenant, principal, active) scope that
    every config lookup must carry is enforced in one place instead of being
    retyped at this call site.

    The three columns are read INSIDE the session and returned as plain values:
    the config row itself never escapes the session, so no caller can touch a
    detached instance, and the auth decision is resolved exactly once per
    delivery.
    """
    from src.core.database.repositories.push_notification_config import PushNotificationConfigRepository

    with get_db_session() as db:
        config = PushNotificationConfigRepository(db, tenant_id).find_by_url(
            principal_id, webhook_url, active_only=True
        )
        if config is None:
            return None, None, None
        return config.authentication_type, config.authentication_token, config.validation_token


def _approval_webhook_headers(validation_token: str | None) -> dict[str, str]:
    """Build HTTP headers for an order-approval webhook POST.

    Takes the already-resolved authentication rather than the config row,
    so the auth decision is made exactly once per delivery (in
    :func:`_send_approval_webhook`) and this function cannot reach a different
    answer than the signing branch did.

    ``validation_token`` stays outside the resolver deliberately: this sender
    emits ``X-Webhook-Token`` and ``protocol_webhook_service`` does not, so
    folding it into the shared decision would silently change one sender's
    headers under cover of unification.
    """
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "AdCP-Sales-Agent/1.0 (Order Approval Notifications)",
    }
    # No auth ladder here any more: the seam applies whatever the registered scheme
    # requires. X-Webhook-Token STAYS, because it is sender-local — this sender
    # emits it and protocol_webhook_service does not, so folding it into the shared
    # decision would silently change one sender's headers under cover of unification.
    if validation_token:
        headers["X-Webhook-Token"] = validation_token
    return headers


def _post_approval_webhook(
    webhook_url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    scheme: str | None = None,
    credentials: str | None = None,
    tenant_id: str | None = None,
    principal_id: str | None = None,
    stop_signal: threading.Event | None = None,
) -> WebhookDeliveryOutcome | None:
    """POST the approval payload through the egress seam and say what became of it.

    The seam owns every address and transport decision this function used to make
    for itself, which is why none of them is restated here: https-only, reserved-
    range refusal and resolve-once IP pinning (so the send-time SSRF gate is
    subsumed — there is no separate pre-flight check to run), refusing to follow
    redirects, the response-size cap, what counts as retryable (4xx terminal,
    5xx/429 retried), and BR-RULE-029's 1s/2s/4s-plus-jitter backoff.

    Authentication is likewise one decision, made once, at the seam. The stored
    PRIMITIVES go over as ``scheme=`` / ``credentials=`` (never a type this caller
    constructed and would have to interpret a ``ValidationError`` from), and
    ``signer=`` carries the tenant's RFC 9421 strategy for the arm the pinned
    schema selects by the ABSENCE of an ``authentication`` block (security.mdx @
    v3.1.1 :1424). Handing over a strategy rather than a signature is the point:
    the seam invokes ``build_auth_headers`` once PER ATTEMPT over
    ``request.content``, so every retry carries a fresh ``nonce`` over the exact
    bytes httpx is about to transmit — a signature computed once above a retry
    loop is one a conformant receiver must reject on attempt two.

    What stays local is the logging contract: every message names the SANITIZED
    URL, never the raw one, so a webhook URL carrying credentials or a token in
    its query string cannot reach the logs.

    ``stop_signal`` is the last boundary a cancelled approval can still stop at
    inside this module. It is passed in rather than looked up from the registry
    so this helper stays ignorant of approval bookkeeping — it only needs "has
    the caller been asked to stop". Its reach narrowed when the retry loop moved
    behind the seam: the interruptible ``Event.wait`` that replaced
    ``time.sleep(2 ** attempt)`` has no loop left to sit in, because the seam
    owns attempt count and backoff and exposes no cancellation hook. So the
    check happens HERE, before the hand-off — a cancelled approval never enters
    a three-attempt delivery it could no longer be pulled out of. It does NOT
    abort a delivery already in flight; do not read it as if it did.

    Returns ``None`` — never a fabricated outcome — when the approval was
    cancelled before the dial. ``WebhookDeliveryOutcome.kind`` is a closed Literal
    (delivered / refused_destination / refused_auth / client_error / exhausted)
    and none of them means "not attempted"; reusing ``refused_destination`` would
    claim a policy refused a URL that was never judged. Absence is the honest
    answer.
    """
    safe_url = webhook_url_for_log(webhook_url)
    if stop_signal is not None and stop_signal.is_set():
        # The cancel landed before we dialled, which is the only moment this
        # module still controls. Logged at INFO, not WARNING: a cancelled
        # approval not sending its webhook is the requested outcome, not a fault.
        logger.info("Approval webhook to %s not sent: the approval was cancelled", safe_url)
        return None

    # The tenant's RFC 9421 strategy, resolved on a session the signing layer opens and
    # CLOSES here, before ``deliver_webhook`` below can dial anything (#1757). One shared
    # ``delivery_signer_for_tenant`` rather than a local composition of ``signing_repo`` +
    # ``webhook_delivery_signer``: all three webhook senders needed the identical
    # open-read-close, and three copies is how the key a delivery is signed with starts
    # depending on which transport carried it.
    #
    # No ``try``, and that is the no-silent-downgrade rule. ``None`` is returned only for
    # the DECIDED postures (no tenant/repository, or published capabilities that already
    # say ``webhook_signing.supported=false``), which mean "this receiver was told not to
    # expect a Signature header" and are delivered plain by the seam. Every other outcome
    # RAISES out of the helper — notably ``AdCPConfigurationError`` when the key's ``alg``
    # contradicts the declared ``webhook_signing.algorithms`` — and PROPAGATES past the
    # call below, so nothing is serialized and nothing is sent. This sender lets it reach
    # the two polling-thread callers that already wrap their call; the other two senders
    # book the same raise their own way, which is why the helper resolves and never handles.
    #
    # Resolved UNCONDITIONALLY, without first asking whether the stored registration
    # selects a legacy arm. That is the seam's stated contract (``_headers_for``: "a
    # caller reading a stored row cannot know which arm the row selects, so it passes
    # the tenant's signer unconditionally and this match decides"), and re-deriving the
    # arm here is precisely the duplicated selector #1802 exists to delete. Consequence,
    # stated rather than discovered: a tenant whose 9421 declaration is inconsistent now
    # fails loudly even on a legacy-registered delivery, where the old SDK path returned
    # early and never looked.
    signer = delivery_signer_for_tenant(tenant_id)

    outcome = deliver_webhook(
        webhook_url,
        payload,
        scheme=scheme,
        credentials=credentials,
        headers=headers,
        timeout=10.0,
        max_attempts=3,
        signer=signer,
    )

    if outcome.kind == "refused_auth":
        # FAIL-CLOSED BACKSTOP -- deliberately log-and-return, and deliberately NOT
        # a raise. This is not the primary refusal: a non-conforming registration is
        # rejected at INGEST, where a request still exists to refuse into and the
        # buyer -- the only party who can fix it -- actually sees it.
        #
        # By the time control reaches here we are on a daemon thread, after
        # create_media_buy already returned, with the approval committed; the outcome
        # returned from here is booked by nobody who could act on it, and this
        # function's exceptions are blanket-caught one frame up by
        # _mark_approval_complete / _mark_approval_failed. There is no caller left
        # that could act on a raise, and TestExhaustedDeliveryIsSilent grades that
        # this path stays non-raising. So the backstop's job is narrow: never let an
        # unauthenticated request reach a receiver that asked to be authenticated.
        #
        # This does NOT cite "No Quiet Failures" -- that rule's worked example bans
        # exactly this shape, and the honest reason it is an exception is above. It is
        # also NOT the arm a failed signer resolution takes: that one raises above,
        # before deliver_webhook is reached, because an unsignable delivery must not
        # be downgraded to an unsigned one.
        logger.error(
            "Refusing to send approval webhook to %s: %s (tenant=%s, principal=%s)",
            safe_url,
            outcome.detail or outcome.reason,
            tenant_id,
            principal_id,
        )
    elif outcome.kind == "refused_destination":
        # The URL never left the process. Deliberately opaque: the seam has already
        # logged which policy refused it and why. ``attempts`` is zero, so ``signer``
        # was never invoked and no unsigned body was ever produced to fall back to.
        # Severity carried on the outcome, not chosen here (#1802).
        logger.log(outcome.log_level, "Approval webhook to %s was refused by egress policy", safe_url)
    elif outcome.kind != "delivered":
        logger.error(
            "Failed to send approval webhook to %s after %s attempts (last status: %s)",
            safe_url,
            outcome.attempts,
            outcome.http_status,
        )
    else:
        logger.info(
            "Approval webhook sent to %s (status: %s, attempts: %s)",
            safe_url,
            payload.get("status"),
            outcome.attempts,
        )
    return outcome


def _send_approval_webhook(
    webhook_url: str,
    tenant_id: str,
    principal_id: str,
    media_buy_id: str,
    status: str,
    message: str,
    order_id: str | None = None,
    attempts: int | None = None,
    stop_signal: threading.Event | None = None,
) -> WebhookDeliveryOutcome | None:
    """Send webhook notification for approval status update.

    Returns the seam's :class:`~src.core.webhooks.delivery.WebhookDeliveryOutcome` rather
    than ``None``. That is what stops a refused destination being indistinguishable from a
    delivery to everything upstream — the defect the deleted
    ``_reject_unsafe_approval_webhook_url`` bool had, and which a bare ``return`` after a
    log line would quietly reinstate.

    There is deliberately no blanket ``except Exception`` around this body any more. It
    used to reduce EVERY failure to one log line, including the two that must not be
    reduced: a tenant whose RFC 9421 signer cannot be built (see
    :func:`~src.core.signing.outbound.delivery_signer_for_tenant`, resolved in
    :func:`_post_approval_webhook` — that must fail the delivery, never downgrade it to
    an unsigned send) and a failure to read the registration at all. Transport failure no
    longer needs the guard, because it is an outcome rather than an exception. Both
    callers, :func:`_mark_approval_complete` and :func:`_mark_approval_failed`, already
    wrap their call, so nothing escapes into the polling thread.

    Args:
        webhook_url: Webhook URL to POST to
        tenant_id: Tenant identifier
        principal_id: Principal identifier
        media_buy_id: Media buy identifier
        status: Approval status (approved, failed)
        message: Status message
        order_id: GAM order ID (if available)
        attempts: Number of polling attempts (if available)
        stop_signal: The approval's cancel Event, when one is running. Checked
            before the delivery is handed to the egress seam; None means
            "nothing to cancel", which is what every non-worker caller passes.
    """
    from adcp.webhooks import generate_webhook_idempotency_key

    payload: dict[str, Any] = {
        "event": "order_approval_update",
        "media_buy_id": media_buy_id,
        "status": status,
        "message": message,
        "timestamp": datetime.now(UTC).isoformat(),
        "tenant_id": tenant_id,
        "principal_id": principal_id,
        # Carried in the BODY, exactly where the SDK sender this call replaces injected
        # it (``WebhookSender.send_raw``: ``{**payload, "idempotency_key": key}``), so
        # routing through the seam does not quietly cost the receiver its dedup key.
        # ONE key per distinct EVENT: the seam serializes once and retries those same
        # bytes, so every attempt of this event carries this key and no other.
        "idempotency_key": generate_webhook_idempotency_key(),
    }

    if order_id:
        payload["order_id"] = order_id
    if attempts is not None:
        payload["attempts"] = attempts

    scheme, credentials, validation_token = _lookup_approval_webhook_auth(tenant_id, principal_id, webhook_url)

    # The egress seam validates the URL as part of sending it, so there is no
    # separate SSRF pre-flight here: one refusal path, raised as
    # OutboundRequestBlocked before any connection is attempted.
    return _post_approval_webhook(
        webhook_url,
        payload,
        _approval_webhook_headers(validation_token),
        scheme=scheme,
        credentials=credentials,
        tenant_id=tenant_id,
        principal_id=principal_id,
        # Threaded through from the caller, not looked up here: _send_approval_webhook
        # is called from the worker thread AND from tests with no approval row at all,
        # so "no signal" has to stay a legal, meaningful argument.
        stop_signal=stop_signal,
    )


def get_active_approvals() -> list[str]:
    """Get list of approval IDs currently running in background threads.

    Reaps dead threads on read so the returned list reflects live state
    even if the worker's ``finally`` cleanup didn't fire.
    """
    return _active_approvals.list_active()


def is_approval_running(approval_id: str) -> bool:
    """Check if an approval is currently running in a background thread.

    Reaps dead threads on read — an approval_id with a dead thread is no
    longer running, so this returns False (and the entry is pruned).
    """
    return _active_approvals.contains(approval_id)


def get_approval_status(approval_id: str) -> dict[str, Any] | None:
    """Get current status of an approval job.

    Args:
        approval_id: Approval job identifier

    Returns:
        Dictionary with approval status or None if not found
    """
    try:
        with get_db_session() as db:
            stmt = select(SyncJob).where(SyncJob.sync_id == approval_id)
            approval_job = db.scalars(stmt).first()

            if not approval_job:
                return None

            started_at_iso = None
            if approval_job.started_at is not None:
                # Handle both datetime and SQLAlchemy DateTime objects
                if hasattr(approval_job.started_at, "isoformat"):
                    started_at_iso = approval_job.started_at.isoformat()
                else:
                    started_at_iso = str(approval_job.started_at)

            completed_at_iso = None
            if approval_job.completed_at is not None:
                # Handle both datetime and SQLAlchemy DateTime objects
                if hasattr(approval_job.completed_at, "isoformat"):
                    completed_at_iso = approval_job.completed_at.isoformat()
                else:
                    completed_at_iso = str(approval_job.completed_at)

            return {
                "approval_id": approval_id,
                "status": approval_job.status,
                "started_at": started_at_iso,
                "completed_at": completed_at_iso,
                "progress": approval_job.progress,
                "error_message": approval_job.error_message,
                "summary": approval_job.summary,
            }
    except Exception as e:
        logger.error(f"Error getting approval status: {e}")
        return None
