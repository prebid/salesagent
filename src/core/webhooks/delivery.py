"""The delivery-domain values a webhook conclusion is written from.

Lives above the SSRF seam, not inside it. ``src/core/security/webhook_egress``
owns bytes and destinations -- signing a body, choosing an address, refusing
one. WHO a delivery was for and WHAT became of it are domain facts that the
persistence layer and both senders read, and parking them in the security
package forced ``src/core/database/repositories/delivery.py`` to import out of
``src.core.security`` -- persistence depending on the security package
(salesagent-pldmk.7, review pattern #4 / AR-01).

``WebhookTaskContext``'s own docstring named the bind it was written under: "a
repository importing a dataclass out of a service module would invert the
layering." Both horns were real while the only two homes on offer were the
security package and ``src/services/``. This module is the third: a domain home
that neither side inverts to reach.

Deliberately holds no persistence encoding. ``_OUTCOME_STATUS`` -- the
``kind -> webhook_delivery_log.status`` mapping -- stays in the repository,
because its VALUES ("success", "refused", "failed") are column vocabulary. A
domain module naming DB column values would trade the inversion this move
deletes for one pointing the other way.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from src.core.exceptions import AdCPInvalidRequestError

if TYPE_CHECKING:
    from adcp.types import McpWebhookPayload
    from adcp.webhooks import GeneratedTaskStatus
    from pydantic import BaseModel as PydanticBaseModel

RefusalReason = Literal[
    "no_credentials",
    "credentials_too_short",
    "scheme_not_in_spec",
    "multi_scheme",
    "no_scheme",
]


@dataclass(frozen=True, slots=True)
class WebhookDeliveryOutcome:
    """What became of one webhook delivery attempt. The seam's only return value.

    Senders used to conclude in ``bool`` — or in an exception they each caught
    differently — so "refused", "failed after retries" and "the receiver said no"
    all arrived as the same nothing, and each sender re-derived its own failure
    literals from whatever it happened to catch. This type carries the conclusion
    to whoever needs it instead.

    ``detail`` is PRE-SANITIZED at construction: never a URL, never a credential.
    ``payload_size_bytes`` is carried because it maps 1:1 onto
    ``WebhookDeliveryLog.payload_size_bytes`` and is the reason the protocol
    sender used to reach past the seam for ``len(body_bytes)`` — which is why the
    async twin had no caller.
    """

    kind: Literal["delivered", "refused_destination", "refused_auth", "client_error", "exhausted"]
    attempts: int
    http_status: int | None = None
    detail: str | None = None
    payload_size_bytes: int | None = None
    reason: RefusalReason | None = None
    scheme: str | None = None

    @property
    def log_level(self) -> int:
        """The severity this outcome is logged at, decided once for every sender.

        Four senders logged the same outcome at two different levels --
        ``refused_destination`` reached the log as ``warning`` from
        ``webhook_delivery_service`` and ``order_approval_service`` and as ``error``
        from ``protocol_webhook_service`` and ``webhook_delivery``. An operator
        grepping for a refused destination found half of them, and which half
        depended on which sender happened to fire (salesagent-pldmk.39).

        The level belongs to WHAT HAPPENED, not to who noticed, so it is a property
        of the outcome. ``client_error`` is the one WARNING: the receiver answered
        and said no, which is the buyer's configuration to fix and not a fault on
        this side. Everything that is not a delivery is an ERROR -- a destination
        that refuses, an authentication this seller cannot send, or retries
        exhausted all need an operator. A delivery is INFO.
        """
        if self.kind == "delivered":
            return logging.INFO
        if self.kind == "client_error":
            return logging.WARNING
        return logging.ERROR

    @classmethod
    def unexpected(cls, exception_type: str) -> WebhookDeliveryOutcome:
        """A non-transport failure, named by its EXCEPTION TYPE and nothing else.

        The two senders that conclude on a generic exception used to build this
        outcome inline with ``detail=str(e)``. That let a foreign exception's
        text ride into ``detail`` -- and ``detail`` is not an in-memory
        convenience: it is written verbatim to
        ``webhook_delivery_log.error_message`` and emitted as an audit warning.
        ``IpPinnedTransport``'s RuntimeError names the pinned host and the host
        it refused to connect to, so ``str(e)`` disclosed a destination into
        durable storage.

        The type name is diagnostic and carries nothing the buyer supplied. The
        exception's own message stays in the log line beside the call, where an
        operator can read it, and never enters the outcome.

        This does NOT make ``detail=str(e)`` unwritable -- this is a public
        frozen dataclass and a caller can still construct one by hand. It makes
        the sanitized form the named and convenient one. A future third
        out-of-module site could reconstruct the defect, and would be invisible
        to the seam-scoped outcome tests; that residual is accepted knowingly.
        """
        return cls(kind="exhausted", attempts=0, detail=f"delivery failed with an unexpected {exception_type}")


#: The internal ``task_type`` labels that earn a ``webhook_delivery_log`` row, and the ONE
#: place the pair is written down. Two senders answer about the same delivery under two
#: names -- ``WebhookDeliveryService`` stamps ``delivery_report``, the live server's
#: ``DeliveryWebhookScheduler`` stamps ``media_buy_delivery`` -- and this module has always
#: admitted both. Naming it lets a reader of the log (a test asserting an outcome was
#: recorded, say) be sender-AGNOSTIC by importing the same authority the writer consults,
#: instead of restating one of the two literals and silently grading only that sender.
SCHEDULER_SEQUENCE_TASK_TYPE = "media_buy_delivery"
DELIVERY_LOG_TASK_TYPES = ("delivery_report", SCHEDULER_SEQUENCE_TASK_TYPE)


@dataclass(frozen=True, slots=True)
class WebhookTaskContext:
    """A delivery's task identity, constructed once and consumed identically
    by all three failure branches and the success path in
    ``_send_with_retry_and_logging``.

    Absorbs the metadata/payload pluck block that used to run inline at the
    top of ``_send_with_retry_and_logging`` — repeating that pluck (or,
    worse, re-threading its results as twelve independent kwargs at three
    call sites) is how one of them ends up silently dropped at one site.

    Lives HERE, beside :class:`WebhookDeliveryOutcome`, rather than in
    ``src/services/``: these are the two values
    ``DeliveryRepository.record_outcome`` consumes — WHO the delivery was for
    and WHAT became of it — and a repository importing a dataclass out of a
    service module would invert the layering. Nothing about task identity is
    sender-specific, which is the point: both senders build one of these.
    """

    task_id: str
    task_type: str | None
    tenant_id: str | None
    principal_id: str | None
    media_buy_id: str | None
    sequence_number: int
    notification_type: str | None
    buyer_context: dict[str, Any] | None = None

    @property
    def records_delivery_log(self) -> bool:
        """Whether this delivery is eligible for a ``webhook_delivery_log`` row.

        Spells the gating condition that used to appear twice (once per
        failure/success branch) exactly once.
        """
        return (
            self.task_type in DELIVERY_LOG_TASK_TYPES
            and bool(self.media_buy_id)
            and bool(self.tenant_id)
            and bool(self.principal_id)
        )


def build_webhook_envelope(
    *,
    task: WebhookTaskContext,
    status: GeneratedTaskStatus,
    result: PydanticBaseModel | dict[str, Any],
    operation_id: str | None = None,
    token: str | None = None,
) -> McpWebhookPayload:
    """THE shape of every AdCP webhook this seller POSTs.

    One builder for both senders. ``L3/webhooks.mdx`` :217 separates the wire
    ENVELOPE from the task-specific ``result`` and says the result "is not valid as the
    top-level POST body by itself"; :308 makes the envelope a function of the registration
    CHANNEL, and every registration this seller accepts arrives through the AdCP one. So
    there is exactly one body shape, and this is where it is decided.

    It had been decided in two places, and they disagreed:
    ``WebhookDeliveryService.send_delivery_webhook`` posted the flat delivery report --
    the page's own counter-example (:254) -- while ``delivery_webhook_scheduler`` posted
    the envelope, so an in-process test and a live receiver graded different shapes and
    an assertion true of one was vacuous against the other (prebid/salesagent#2058).

    ``task.task_type`` is the INTERNAL label ("delivery_report", "media_buy_delivery"),
    kept for the delivery-log column and the guards that key on it;
    ``validate_webhook_task_type`` coerces the wire value to the pinned ``TaskType`` enum.

    ``operation_id`` and ``token`` come off the REGISTRATION the delivery is going to, and
    both carry echo obligations: core/push-notification-config.json says the seller "MUST
    echo this value verbatim into every webhook payload", and ``operation_id`` is a
    REQUIRED property of the envelope, so omitting it makes the body schema-invalid. The
    spec also forbids recovering ``operation_id`` by parsing the receiver URL, so a
    registration that did not carry one leaves nothing to echo.
    """
    from adcp import create_mcp_webhook_payload

    from src.core.webhook_validator import validate_webhook_task_type

    if operation_id is None:
        # Refused HERE, where the one envelope shape is decided, rather than passed on as
        # ``None``. core/push-notification-config.json leaves ``operation_id`` optional on
        # the REGISTRATION while core/mcp-webhook-payload.json makes it required on the
        # ENVELOPE, and the spec forbids recovering it by parsing the receiver URL -- so a
        # registration without one names no deliverable webhook. the pinned SDK typed the
        # parameter ``str | None`` and built a schema-invalid body; the pinned SDK types it ``str``
        # and refuses. This is the same refusal, raised by the seller with the reason.
        #
        # TYPED, not ``ValueError``. It used to be a bare ``ValueError`` carrying the
        # reason as a sentence, and the two senders then could not tell it apart from
        # an arbitrary runtime fault: both held an ``except Exception`` whose job was to
        # keep a transport failure from breaking the work around it, so a DELIBERATE
        # refusal with a buyer-correctable cause went into the same log-and-continue as
        # a dropped socket. ``AdCPInvalidRequestError`` is the code AdCP.1
        # ``L3/webhooks.mdx`` :141 names for this condition, and being a typed refusal
        # is what lets each sender give it the shape its own route is owed: the
        # registration gate answers the buyer, the scheduler suppresses the stream.
        #
        # No text is authored here. ``message``/``recovery``/``suggestion`` are
        # read-only over CODE_TABLE (ADR-010); ``field`` is the one locatable fact, and
        # it names ``operation_id`` without a container prefix because this builder
        # serves both registration shapes -- a ``push_notification_config`` and a
        # ``reporting_webhook``. Each sender's own refusal names the prefixed field.
        raise AdCPInvalidRequestError(field="operation_id")

    payload = create_mcp_webhook_payload(
        task_id=task.task_id,
        status=status,
        task_type=validate_webhook_task_type(task.task_type or ""),
        result=result,
        operation_id=operation_id,
        token=token,
    )

    # Adopt the SDK-built value without a second serialization policy. Context is
    # stamped by the same boundary writer as ordinary responses, never by callers.
    from src.core.schemas.notification import TaskWebhookPayload
    from src.core.tools._boundary import stamp_context

    # The SDK deliberately assigns result after envelope validation: its union
    # would coerce a report dict and inject defaults. Preserve that same value
    # while adopting only the envelope for its missing context declaration.
    result_value = payload.result
    payload.result = None
    envelope = TaskWebhookPayload.model_validate(payload, from_attributes=True)
    envelope.result = result_value
    return stamp_context(task.buyer_context, envelope)
