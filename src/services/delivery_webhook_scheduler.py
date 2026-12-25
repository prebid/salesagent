"""
Delivery Webhook Scheduler

Sends daily delivery reports via webhooks for media buys that have configured reporting_webhook.
This runs as a background task and sends reports when GAM data is fresh (after 4 AM PT daily).
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from adcp.types import GeneratedTaskStatus as AdcpTaskStatus
from adcp.types.domains.media_buy.get_media_buy_delivery_response import (
    NotificationType,
)  # TODO: no stable alias — response-level NotificationType differs from top-level
from sqlalchemy import func, select

from src.core.config import get_settings
from src.core.database.database_session import get_db_session
from src.core.database.models import PersistedMediaBuyStatus, WebhookDeliveryLog
from src.core.database.models import PushNotificationConfig as DBPushNotificationConfig
from src.core.database.repositories import MediaBuyRepository
from src.core.database.repositories.delivery import DeliveryRepository
from src.core.exceptions import AdCPSalesAgentError, AdCPValidationError
from src.core.schemas import GetMediaBuyDeliveryResponse
from src.core.tools.media_buy_delivery import delivery_for_media_buy, stamp_poll_sequence
from src.core.utils import utc_flight_start
from src.core.webhooks.delivery import SCHEDULER_SEQUENCE_TASK_TYPE, WebhookTaskContext
from src.core.webhooks.registration import (
    REPORTING_STREAM_ID_FIELD,
    accept_push_notification_config,
    reporting_stream_id_missing,
    stored_registration_fields,
)
from src.services.protocol_webhook_service import get_protocol_webhook_service

logger = logging.getLogger(__name__)


class DeliveryWebhookScheduler:
    """Scheduler for sending delivery reports via webhooks."""

    def __init__(self) -> None:
        self.webhook_service = get_protocol_webhook_service()
        self.is_running = False
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        # 1 hour because AdCP protocol has frequency options hourly, daily and monthly;
        # DELIVERY_WEBHOOK_INTERVAL shortens it for testing. Read when the scheduler starts.
        self._sleep_interval_seconds = 3600

    async def start(self) -> None:
        """Start the scheduler background task."""
        async with self._lock:
            if self.is_running:
                logger.warning("Delivery webhook scheduler is already running")
                return

            self._sleep_interval_seconds = get_settings().limits.delivery_webhook_interval
            self.is_running = True
            self._task = asyncio.create_task(self._run_scheduler())
            logger.info("Delivery webhook scheduler started")

    async def stop(self) -> None:
        """Stop the scheduler background task."""
        async with self._lock:
            if not self.is_running:
                return

            self.is_running = False
            if self._task:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            logger.info("Delivery webhook scheduler stopped")

    async def _run_scheduler(self) -> None:
        """Main scheduler loop - runs on a fixed hourly cadence.

        Sends immediately on startup (duplicate check prevents re-sending if
        already sent in last 24 hours), then continues on hourly cadence.
        """
        while self.is_running:
            try:
                await self._send_reports()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in delivery webhook scheduler: {e}", exc_info=True)
            finally:
                # Wait before next batch
                await asyncio.sleep(self._sleep_interval_seconds)

    async def _send_reports(self) -> None:
        """Send reports for all active media buys with configured webhooks."""
        logger.info("Starting scheduled delivery report webhook batch")

        try:
            with get_db_session() as session:
                # Find all active media buys (cross-tenant scheduler query)
                media_buys = MediaBuyRepository.get_all_by_statuses(
                    session, {PersistedMediaBuyStatus.ACTIVE, PersistedMediaBuyStatus.APPROVED}
                )

                reports_sent = 0
                errors = 0

                for media_buy in media_buys:
                    try:
                        # Check if this media buy has a reporting webhook configured
                        raw_request = media_buy.raw_request or {}
                        reporting_webhook = raw_request.get("reporting_webhook")

                        if not reporting_webhook:
                            continue

                        # Send delivery report
                        if await self._send_report_for_media_buy(media_buy, reporting_webhook, session):
                            reports_sent += 1
                        else:
                            errors += 1

                    except AdCPSalesAgentError as refusal:
                        # A SELLER'S REFUSAL, told apart from a failure to send. This arm
                        # is what narrows the ``except Exception`` below to the thing it
                        # was written for — keeping ONE buy's transport or infrastructure
                        # fault from killing the batch — because until it existed that
                        # handler also absorbed every deliberate refusal raised anywhere
                        # under the send, including the envelope builder's missing-
                        # ``operation_id`` refusal, under the same "Error sending report"
                        # sentence and with the same traceback.
                        #
                        # Logged with the refusal's CODE and FIELD, which are the two
                        # facts that make the affected streams enumerable; no text is
                        # read off it, because ``message`` is a read-only property over
                        # CODE_TABLE and reads the same for every raise of the code
                        # (ADR-010). Still counted as an error and still not re-raised:
                        # the batch owes the other buys their reports.
                        logger.error(
                            "Refusing to send delivery report for media buy %s: %s on %s",
                            media_buy.media_buy_id,
                            refusal.error_code,
                            refusal.field or "the registration",
                        )
                        errors += 1
                    except Exception as e:
                        logger.error(f"Error sending report for media buy {media_buy.media_buy_id}: {e}", exc_info=True)
                        errors += 1

                logger.info(f"Daily delivery report batch complete: {reports_sent} sent, {errors} errors")

        except Exception as e:
            logger.error(f"Error in daily delivery report batch: {e}", exc_info=True)

    async def trigger_report_for_media_buy_by_id(self, media_buy_id: str, tenant_id: str) -> bool:
        """Manually trigger a delivery report for a single media buy by ID.

        This method manages its own database session to avoid detached instance errors.

        Args:
            media_buy_id: The media buy ID
            tenant_id: The tenant ID

        Returns:
            bool: True if report was triggered successfully, False otherwise
        """
        try:
            with get_db_session() as session:
                repo = MediaBuyRepository(session, tenant_id)
                media_buy = repo.get_by_id(media_buy_id)

                if not media_buy:
                    logger.warning(f"Cannot trigger report: Media buy {media_buy_id} not found")
                    return False

                raw_request = media_buy.raw_request or {}
                reporting_webhook = raw_request.get("reporting_webhook")

                if not reporting_webhook:
                    logger.warning(f"Cannot trigger report: No reporting_webhook configured for {media_buy_id}")
                    return False

                # Force sending even if already sent today (for testing)
                return await self._send_report_for_media_buy(media_buy, reporting_webhook, session, force=True)
        except Exception as e:
            logger.error(f"Error manually triggering report for {media_buy_id}: {e}", exc_info=True)
            return False

    async def _send_report_for_media_buy(
        self, media_buy: Any, reporting_webhook: dict, session: Any, force: bool = False
    ) -> bool:
        """Send a delivery report for a single media buy, and report WHETHER IT WENT.

        Returns the sender's own verdict rather than ``None``. It used to return nothing
        and discard ``notify()``'s bool, so every caller treated "we reached the end of
        this function" as "the buyer was told" -- and the two are not the same. A
        delivery refused by the egress policy before any connection (a blocked
        destination), or refused for an unusable stored registration, still walked off
        the end of this function, so the admin trigger flashed "Sent" and the daily batch
        counted a report the buyer never received. That is the quiet failure the
        no-quiet-failures rule exists to forbid: the one surface an operator has for
        "did this go out" answered yes for a webhook that was blocked.

        Every early return above is likewise ``False`` now, for the same reason and with
        the same meaning: a decline is a verdict, not a success.

        Args:
            media_buy: MediaBuy database model
            reporting_webhook: Webhook configuration dict
            session: Database session
            force: If True, bypass the duplicate-send check. It no longer bypasses a
                cadence check, because there is none here to bypass -- see the note
                below where one used to stand (salesagent-8qela.171).

        Returns:
            bool: True only if the sender reported the delivery as made.
        """
        # Captured as a plain str up front: everything after the release below runs
        # against EXPIRED ORM instances, so a post-send ``media_buy.media_buy_id``
        # would silently re-open a transaction just to format a log line.
        media_buy_id = media_buy.media_buy_id
        try:
            # SUPPRESS THE STREAM, which is this route's sanctioned shape. AdCP.1
            # L3/webhooks.mdx :666 — "A registration without a buyer-supplied ID cannot
            # enable this interim delivery path. Flag the missing value for the buyer
            # and suppress scheduled sends; do not fabricate an ID or extract one from
            # the URL."
            #
            # FIRST, before the frequency check and before any delivery is gathered.
            # The one envelope builder refuses this registration either way
            # (``operation_id`` is REQUIRED on ``core/mcp-webhook-payload.json`` and :143
            # forbids reading one off the URL), but that refusal arrived here as an
            # exception AFTER the adapter had been queried and the whole report
            # assembled, and the batch loop's ``except Exception`` then logged it as a
            # send error and moved on — so a buyer whose registration predates the
            # correlation agreement got silence, counted as a failure to deliver rather
            # than named as a suppressed stream. Asking at the top turns that into a
            # stated verdict and spends no adapter call on a stream that cannot send.
            #
            # The buyer's half of :666 — the flag — is not this log line and cannot be:
            # this runs in a background batch with no request to answer. It is carried
            # by ``get_media_buy_delivery``, which reads the same registration and
            # reports the same code as an advisory, on the read :667 points the buyer at
            # while they arrange support.
            if reporting_stream_id_missing(reporting_webhook):
                logger.error(
                    "Suppressing scheduled delivery report for media buy %s: its %s is absent, "
                    "so there is no correlation id to echo and L3/webhooks.mdx :666 "
                    "forbids fabricating one or reading it off the URL. The buyer must re-register "
                    "with an id before reports resume (tenant=%s, principal=%s)",
                    media_buy_id,
                    REPORTING_STREAM_ID_FIELD,
                    media_buy.tenant_id,
                    media_buy.principal_id,
                )
                return False

            # NO CADENCE CHECK HERE, deliberately. One stood here and was DEAD: it read
            # ``reporting_webhook["frequency"]`` while the stored document carries
            # ``reporting_frequency`` -- the key the pinned type declares, written by
            # ``req.model_dump(mode="json")`` at
            # ``MediaBuyRepository.create_from_request`` -- so ``raw_freq`` was
            # unconditionally "daily" and the skip could never fire. A non-daily
            # registration was therefore DELIVERED DAILY rather than refused or honoured
            # (salesagent-8qela.171). After that was measured, nothing anywhere wrote
            # "frequency": not this repo's source, not its fixtures.
            #
            # DELETED rather than repaired. ``create_media_buy`` now REFUSES a cadence the
            # buy's products do not advertise, so a non-daily registration cannot reach
            # this scheduler at all and a repaired skip here would guard nothing -- two
            # mechanisms for one obligation, the second at a layer where the buyer cannot
            # be told. Repairing it would also have converted an existing buyer's daily
            # reports into silence, which is a delivered -> never-delivered change this
            # repo requires an owner sign-off for; the refusal is prospective and takes
            # nothing from anyone. Pre-existing non-daily rows keep their current daily
            # delivery, which salesagent-8qela.177 records.

            # Calculate reporting period for daily frequency: yesterday (full day)
            start_date_obj = datetime.now(UTC).date() - timedelta(days=1)
            end_date_obj = datetime.now(UTC)

            # Check if we've already sent a scheduled delivery_report webhook for this media buy
            # and reporting date. We use created_at::date as the period key.
            if not force:
                # Look back 24 hours to find recent successful webhooks
                one_day_ago = datetime.now(UTC) - timedelta(hours=24)
                existing_stmt = select(WebhookDeliveryLog).where(
                    WebhookDeliveryLog.media_buy_id == media_buy.media_buy_id,
                    WebhookDeliveryLog.task_type == SCHEDULER_SEQUENCE_TASK_TYPE,
                    WebhookDeliveryLog.notification_type == "scheduled",
                    WebhookDeliveryLog.status == "success",
                    WebhookDeliveryLog.created_at > one_day_ago,
                )
                existing_log = session.scalars(existing_stmt).first()
                if existing_log:
                    logger.info(
                        "Skipping daily delivery webhook for media buy %s and date %s – already sent (log id %s)",
                        media_buy.media_buy_id,
                        end_date_obj,
                        existing_log.id,
                    )
                    return False

            delivery_response = delivery_for_media_buy(
                media_buy.tenant_id,
                media_buy.media_buy_id,
                start_date=start_date_obj.strftime("%Y-%m-%d"),
                end_date=end_date_obj.strftime("%Y-%m-%d"),
            )

            if not isinstance(delivery_response, GetMediaBuyDeliveryResponse):
                logger.warning(
                    f"`Couldn't get media_delivery` for {media_buy.media_buy_id}. Result is {delivery_response!r}"
                )
                return False

            # The report numbers this answer in the buyer's delivery sequence, as a buyer's poll
            # does; the read itself writes nothing. Committed here, so a report held or refused
            # below still consumes its number.
            stamp_poll_sequence(
                delivery_response, DeliveryRepository(session, media_buy.tenant_id), media_buy.principal_id
            )
            session.commit()

            # The read reports this buy or it does not. A buy left out of media_buy_deliveries (not
            # found, an adapter failure, a crash in our processing) has nothing to send. A buy it
            # reports is sent with the advisories that ride the answer, such as the one for a buy
            # whose product was deleted (docs/design/ad-server-boundary.md, Products under a live buy).
            if media_buy.media_buy_id not in {d.media_buy_id for d in delivery_response.media_buy_deliveries}:
                logger.warning(
                    f"`Couldn't get media_delivery` for {media_buy.media_buy_id}. The buy is not in the result. Result is {delivery_response!r}"
                )
                return False

            # reporting_delayed + expected_availability is the schema's pair for "data not yet
            # available, expected at T". The circuit-breaker reporting_delayed carries no
            # availability and is not held.
            delayed = [
                d.expected_availability
                for d in delivery_response.media_buy_deliveries
                if d.status == "reporting_delayed" and d.expected_availability is not None
            ]
            if delayed:
                logger.info(
                    "Holding daily delivery webhook for media buy %s: the ad server expects the period complete at %s",
                    media_buy.media_buy_id,
                    max(delayed),
                )
                return False

            # Get sequence number for this webhook (get max sequence + 1)
            sequence_number = 1
            try:
                stmt = select(func.coalesce(func.max(WebhookDeliveryLog.sequence_number), 0)).where(
                    WebhookDeliveryLog.media_buy_id == media_buy.media_buy_id,
                    WebhookDeliveryLog.task_type == SCHEDULER_SEQUENCE_TASK_TYPE,
                )
                max_seq = session.scalar(stmt)
                sequence_number = (max_seq or 0) + 1
            except Exception as e:
                logger.warning(f"Could not get sequence number for media buy {media_buy.media_buy_id}: {e}")

            # Calculate next_expected_at for daily frequency: start of next day (UTC)
            next_day = datetime.now(UTC).date() + timedelta(days=1)
            next_expected_at = utc_flight_start(next_day)

            # Set webhook-specific metadata directly on the response model
            # These fields are defined on the library's GetMediaBuyDeliveryResponse
            delivery_response.notification_type = NotificationType.scheduled
            delivery_response.next_expected_at = next_expected_at
            # The advisories ride the report in errors[]; partial_data says some data is missing.
            delivery_response.partial_data = bool(delivery_response.errors)
            delivery_response.unavailable_count = 0  # TODO: Count reporting_delayed/failed deliveries

            # Extract webhook URL and authentication
            webhook_url = reporting_webhook.get("url")
            if not webhook_url:
                logger.warning(f"No webhook URL configured for media buy {media_buy.media_buy_id}")
                return False

            # A stored row still wins: a real registration outranks whatever the
            # request carried inline.
            config_stmt = select(DBPushNotificationConfig).where(
                DBPushNotificationConfig.principal_id == media_buy.principal_id,
                DBPushNotificationConfig.tenant_id == media_buy.tenant_id,
                DBPushNotificationConfig.url == webhook_url,
                DBPushNotificationConfig.is_active,
            )
            push_notification_config = session.scalars(config_stmt).first()

            if push_notification_config:
                # Detach from session and extract data
                session.expunge(push_notification_config)
            else:
                # No stored row: the sender is handed the GATE'S VALUE, not a
                # config-shaped object built here. send_notification takes
                # DeliverableWebhookTarget, which ValidatedWebhookRegistration
                # satisfies — the same migration made on the A2A path (#1802) when it
                # deleted the detached row fabricated "purely to type-check".
                #
                # This also retires a schemes[0] read. The pinned AuthenticationScheme
                # permits AT MOST ONE scheme, so a two-scheme document must be REFUSED;
                # picking the first silently delivered under a scheme the buyer did not
                # solely request. The gate owns that rule — re-checking len(schemes)
                # here would be a second vocabulary for it.
                #
                # The field set is DERIVED from the pinned config by
                # stored_registration_fields, which also owns the truthy-only rule
                # this site used to spell inline (an empty authentication block
                # keeps meaning "no authentication" and keeps delivering unsigned).
                #
                # It used to list `url` and `authentication` and nothing else, so a
                # reporting registration's `operation_id` was dropped on every read
                # and build_webhook_envelope then refused the delivery: the seller
                # MUST echo it into mcp-webhook-payload.operation_id, where it is
                # REQUIRED, and webhooks.mdx :143 forbids recovering it from the URL.
                # `reporting_webhook.operation_id` is the interim
                # correlation agreement (webhooks.mdx :656-673), carried as an
                # additive field under core/reporting-webhook.json's
                # `additionalProperties: true`; from 3.3 the field is standardized.
                registration_config = stored_registration_fields(reporting_webhook)

                try:
                    push_notification_config = accept_push_notification_config(
                        registration_config, field_prefix="reporting_webhook"
                    )
                except AdCPValidationError as exc:
                    # Outside any request context: a refusal is a logged non-delivery,
                    # never an exception that kills the scheduler loop.
                    logger.warning(
                        f"Refusing to send delivery report for media buy {media_buy.media_buy_id}: "
                        f"its reporting_webhook registration is invalid ({exc})"
                    )
                    return False

            # Wire vs internal task_type distinction:
            # - metadata["task_type"] = "media_buy_delivery" -- internal logging/dedup label
            #   used by protocol_webhook_service guards and WebhookDeliveryLog queries.
            # - SDK task_type = "update_media_buy" -- AdCP spec TaskType enum value
            #   for the wire payload (delivery reports are status updates on media buys).
            # These are intentionally different: the internal label predates the SDK enum
            # and is used for DB filtering, while the wire value must be spec-compliant.
            # Renaming the metadata key is not safe without migrating DB records and
            # updating all 6 protocol_webhook_service guard checks.
            # sequence_number and notification_type are NAMED here, from the values
            # this function computed above (:251-259 and :269), not left at 1/None.
            # They used to be hardcoded, and it did not show: the sender flattened
            # this context to a four-key dict and then re-derived both from the
            # PAYLOAD, which carries the same two values. Now that the typed context
            # travels the whole way to `webhook_delivery_log`, a hardcoded value here
            # would BE the persisted value -- so the caller that knows them states
            # them, which is the point of taking a typed context at all.
            webhook_task = WebhookTaskContext(
                task_id=media_buy.media_buy_id,
                task_type=SCHEDULER_SEQUENCE_TASK_TYPE,
                tenant_id=media_buy.tenant_id,
                principal_id=media_buy.principal_id,
                media_buy_id=media_buy.media_buy_id,
                sequence_number=sequence_number,
                notification_type=delivery_response.notification_type.value
                if delivery_response.notification_type is not None
                else None,
            )

            # RELEASE THE READ TRANSACTION BEFORE ANY SOCKET EXISTS (#1757 — "the rule a
            # connection held across a POST to a buyer-supplied URL would break", stated
            # at protocol_webhook_service._deliver's signer= argument and obeyed there).
            #
            # Everything above is SELECTs plus an expunge; this ends that transaction and
            # drops the locks it holds. Without it the caller's session (BOTH callers open
            # one and pass it in) stays open for the whole delivery — which is the retry
            # ladder, i.e. SECONDS of outbound HTTP to a buyer-controlled endpoint — while
            # holding row locks on webhook_delivery_log. MEASURED, not theorised: a live
            # bdd_e2e worker deadlocked exactly there, pg_stat_activity showing this
            # session "idle in transaction" on push_notification_configs while the BDD
            # harness's per-scenario `TRUNCATE TABLE webhook_delivery_log, ...` waited on
            # an ACCESS EXCLUSIVE lock behind it. Everything queued, /health stopped
            # answering, and the server read as hung while sitting at 0.01% CPU.
            #
            # The comment this replaces claimed the opposite — "Send webhook notification
            # OUTSIDE the session context / This ensures the session is closed before async
            # webhook call". It was never true: the session is the CALLER's and is still
            # open. Committing a read-only transaction is the release; it expires the ORM
            # instances, which is why media_buy_id is captured above and why the batch
            # loop's next iteration refreshes (a short query, holding nothing).
            session.commit()

            delivered = await self.webhook_service.notify(
                push_notification_config,
                task=webhook_task,
                # Delivery reports are status updates on existing media buys, so the
                # wire task_type resolves to update_media_buy; the internal label on
                # the context stays "media_buy_delivery" for the guards and the
                # delivery-log column.
                status=AdcpTaskStatus.completed,
                result=delivery_response,
            )

            if delivered:
                logger.info(f"Sent delivery report webhook for media buy {media_buy_id}")
            else:
                # NOT an exception: the sender already booked the outcome (delivery-log
                # row plus audit entry) and named the reason. Re-raising would turn one
                # buyer's refused destination into a batch-level error and lose the
                # per-media-buy verdict this function now returns.
                logger.warning(
                    f"Delivery report webhook for media buy {media_buy_id} was NOT delivered; "
                    "see the sender's own refusal/failure log line above"
                )
            return bool(delivered)

        except Exception as e:
            logger.error(f"Error sending delivery report for media buy {media_buy_id}: {e}", exc_info=True)
            raise


# Global scheduler instance
_scheduler: DeliveryWebhookScheduler | None = None


def get_delivery_webhook_scheduler() -> DeliveryWebhookScheduler:
    """Get or create global scheduler instance."""
    global _scheduler
    if _scheduler is None:
        _scheduler = DeliveryWebhookScheduler()
    return _scheduler


async def start_delivery_webhook_scheduler():
    """Start the delivery webhook scheduler (called at application startup)."""
    scheduler = get_delivery_webhook_scheduler()
    await scheduler.start()


async def stop_delivery_webhook_scheduler():
    """Stop the delivery webhook scheduler (called at application shutdown)."""
    scheduler = get_delivery_webhook_scheduler()
    await scheduler.stop()
