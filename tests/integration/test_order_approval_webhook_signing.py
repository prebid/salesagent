"""Order-approval notifications must be authenticated the way the buyer registered.

A buyer registers ONE ``PushNotificationConfig`` row (tenant + principal + url +
``authentication_type``). Every AdCP webhook sender now reads that row through the
SAME seam, ``src/core/security/webhook_egress.py``: ``_authentication_or_refusal``
validates the stored pair into a ``PushAuthentication``, ``_headers_for`` matches it
to exactly one of three arms (legacy HMAC-SHA256, Bearer, and the RFC 9421 profile
that the ABSENCE of an ``authentication`` block selects), and
``prepare_signed_request`` serializes the payload ONCE and hands those exact bytes
to ``send``'s ``content=``.

The fourth sender, ``src/services/order_approval_service.py:_send_approval_webhook``,
used to read the same row and handle only ``bearer``/``basic`` — so the
``order_approval_update`` notification arrived with no signature at all, while the
identical registration produced signed deliveries elsewhere (salesagent-98t2). It
now dials ``deliver_webhook`` like the other three (GH #1802), and these two tests
are that fix's regression grade. They drive the real outbound request rather than
calling the seam directly, because the defect was never in the seam — it was in
which sender reached one.

The two tests grade two distinct defects through the same outbound request:

1. ``test_hmac_receiver_gets_a_signed_approval_notification`` — the
   authentication gap. The registered ``HMAC-SHA256`` selector must produce the
   pair the legacy fallback is defined to emit: ``X-AdCP-Signature: sha256=<hex>``
   over ``{unix_timestamp}.{raw_body_bytes}``, plus ``X-AdCP-Timestamp``. Pinned
   AdCP 3.1.1, ``docs/building/by-layer/L3/webhooks.mdx:404-418``;
   ``adcp.sign_legacy_webhook`` (adcp==6.6.0), which ``prepare_signed_request``
   calls, implements exactly that and is the cross-check, not the authority.

2. ``test_non_ascii_approval_notification_is_signed_over_the_bytes_sent`` — the
   re-serialization. The old sender POSTed ``json=payload`` rather than the bytes
   the signature was computed over. Measured fact about the pinned httpx (0.28.1):
   its ``encode_json`` already emits ``separators=(",", ":")`` with
   ``ensure_ascii=False``, so for an ASCII payload ``json=`` and ``content=``
   produce IDENTICAL bytes and an ASCII test proves nothing. The signing core
   serializes with the default ``ensure_ascii=True``, so only a payload carrying a
   NON-ASCII value distinguishes "signed the dict" from "sent the signed bytes".
   That is what the accented/CJK media buy id below is for — it is what makes the
   byte-identity assertion able to fail, not decoration. The ad server's own
   rejection text no longer reaches the buyer (``message`` is fixed text and a log
   reference), so the non-ASCII value travels in ``media_buy_id``; test 2 drives the
   FAILURE path and also asserts the rejection text stays out of the payload.

Test 2 also covers a THIRD defect this reproduction uncovered, since fixed:
``_mark_approval_failed`` committed inside ``with get_db_session()`` — which
EXPIRES the ``SyncJob`` — then read ``approval_job.progress`` after the session had
closed. That raised ``DetachedInstanceError``, the blanket ``except`` swallowed it,
and the buyer was never told the order had failed at all. The progress fields are
now read before that block ends, and the comment at the fix names this file as its
regression test. The ``len(captured) == 1`` leg is what grades it, which is why it
is asserted before any header assertion: "no webhook" and "an unsigned webhook" are
different defects.

Scope: this fixture seeds no signing key, so ``delivery_signer_for_tenant`` answers
the decided ``None`` posture and the RFC 9421 arm is never taken here. The ABSENCE
of a ``Signature`` header is therefore NOT asserted below — on this fixture it would
grade nothing. "Never signed both ways" (pinned AdCP 3.1.1,
``docs/building/by-layer/L1/security.mdx:1425``) is a property of ``_headers_for``'s
three-slot return, and is graded where a signer actually exists.

Both tests assert on the real outbound request, captured by the shared
``tests.helpers.webhook_wire.capture_outbound_webhooks`` (one capture for every
AdCP sender, so C1's suite and this one cannot drift into two): the network is
the only thing stubbed, so the headers and ``.content`` are exactly what the
client would have put on the socket. GAM is mocked at the adapter boundary — it
is a true external.

NOTE (plumbing gap — the stated prerequisite is now MET, the migration is not):
this used to record that the shared e2e receiver discarded headers and raw body
bytes, so it could not grade either defect. Two receivers now can:
``tests/e2e/_webhook_capture.py``'s ``record_raw`` (#1291 C1) and the
TLS-fronted ``tests/e2e/webhook_capture_service.py`` (salesagent-mp53.9), which
stores ``{path, headers, body_b64}`` per delivery.

So the blocker on moving this coverage onto a real socket is gone; the move
itself is tracked as salesagent-og9k.12 and deliberately NOT smuggled in here.
Leaving the old claim in place would have invited the next author to re-derive a
bespoke capture that already exists twice over.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from src.core.operator_errors import logged_failure_pattern
from tests.harness._base import BareIntegrationEnv
from tests.harness.gam import GamSellerMixin
from tests.helpers.webhook_wire import CapturedWebhook, capture_outbound_webhooks


class OrderApprovalWebhookEnv(GamSellerMixin, BareIntegrationEnv):
    """Factory-backed seller state for a signed background completion."""


_TENANT_ID = "tenant_approval_signing"
_PRINCIPAL_ID = "principal_approval_signing"
_MEDIA_BUY_ID = "mb_approval_signing"
_WEBHOOK_URL = "https://buyer.example.com/adcp/order-approval"

#: 43 chars — clears the pinned ``minLength: 32`` on ``PushAuthentication.credentials``
#: that ``_authentication_or_refusal`` enforces for every sender, so the registration is
#: accepted rather than refused and no sender can decline to sign on strength grounds.
_SECRET = "order-approval-shared-secret-0123456789abcd"

#: The advertiser name GAM quotes back in its rejection, which must not reach the buyer.
_ADVERTISER = "Grüße Tōkyō Medien"

#: The fixed text the buyer gets in ``message`` when GAM rejects the order outright.
_NON_RETRYABLE_CONTEXT = "Order approval failed with a non-retryable error"

#: The rejected media buy's id. Non-ASCII on purpose: it is what gives the byte-identity
#: assertion its power (see module docstring).
_NON_ASCII_MEDIA_BUY_ID = "media_buy_rejected_Grüße_東京"


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


def _register_hmac_receiver(env, media_buy_id: str) -> None:
    """Seed the buyer that registered HMAC-SHA256 for this webhook URL.

    The GAM adapter row is what lets the approval poller reach its ad-server
    branch at all (``_run_approval_thread`` refuses to poll — and reports
    ``OrderNotFound`` without a recorded placement); the
    push-notification row is the registration under test.
    """
    from src.core.adapter_types import Placement
    from src.core.database.repositories.placement import PlacementRepository
    from tests.factories import MediaBuyFactory, PushNotificationConfigFactory

    tenant, principal = env.setup_default_data()
    account = env.setup_default_account()
    env.sell_through_gam(advertiser_id="123", products=[])
    MediaBuyFactory(tenant=tenant, principal=principal, account_id=account.account_id, media_buy_id=media_buy_id)
    PlacementRepository(env.get_session(), tenant.tenant_id).save(
        Placement(
            media_buy_id=media_buy_id,
            connection_id=tenant.adapter_config.connection_id,
            order_id="12345",
            advertiser_id="123",
            line_items={},
        )
    )
    PushNotificationConfigFactory(
        tenant=tenant,
        principal=principal,
        url=_WEBHOOK_URL,
        authentication_type="HMAC-SHA256",
        authentication_token=_SECRET,
    )


# ---------------------------------------------------------------------------
# Driving the notification
# ---------------------------------------------------------------------------


@contextmanager
def _gam_order_approval(*, approve_raises: Exception | None) -> Iterator[None]:
    """Stub GAM (a true external) at the adapter boundary.

    ``approve_raises=None`` is the happy path; an exception whose text carries
    neither ``NO_FORECAST_YET`` nor ``ForecastingError`` is the non-retryable
    branch, which reports fixed text and a log reference to the buyer.
    """
    from tests.harness.gam import GAM_CLIENT_PATCH
    from tests.helpers.gam_client import SoapObject, stub_gam_client

    client = stub_gam_client()
    client.created_objects[("OrderService", "createOrders")] = [SoapObject(id=12345, advertiserId=123, status="DRAFT")]
    if approve_raises is not None:
        client.GetService("OrderService").performOrderAction.side_effect = approve_raises
    with patch(GAM_CLIENT_PATCH["gam_client"], return_value=client):
        yield


def _deliver_order_approval_notification(
    *,
    media_buy_id: str,
    approve_raises: Exception | None = None,
) -> CapturedWebhook:
    """Run the background approval to completion; return its outbound request."""
    from src.core.database.repositories.uow import SyncJobUoW
    from src.services.order_approval_service import start_order_approval_background

    with capture_outbound_webhooks() as captured, _gam_order_approval(approve_raises=approve_raises):
        with SyncJobUoW(_TENANT_ID) as unit:
            assert unit.sync_jobs is not None
            start_order_approval_background(
                unit.sync_jobs,
                order_id="12345",
                media_buy_id=media_buy_id,
                principal_id=_PRINCIPAL_ID,
                webhook_url=_WEBHOOK_URL,
                max_attempts=1,
                poll_interval_seconds=0,
            )

        deadline = time.monotonic() + 10.0
        while not captured and time.monotonic() < deadline:
            time.sleep(0.05)

    assert len(captured) == 1, (
        f"expected exactly 1 order_approval_update notification to {_WEBHOOK_URL}, got {len(captured)} — "
        "a registered buyer was not told the outcome at all"
    )
    return captured[0]


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------


def _assert_signature_covers_the_bytes_sent(request: CapturedWebhook) -> None:
    """The receiver must be able to verify the signature over what it received.

    This is deliberately canonicalization-agnostic: it recomputes the HMAC over
    ``request.content`` itself, so it holds for any serialization the sender
    picks — and fails whenever the bytes POSTed are a re-serialization of the
    bytes signed.
    """
    header_names = sorted(request.headers.keys())
    assert "x-adcp-signature" in request.headers, (
        f"order_approval_update was delivered UNSIGNED to a receiver registered as "
        f"authentication_type=HMAC-SHA256; headers were {header_names}"
    )
    assert "x-adcp-timestamp" in request.headers, (
        f"signature header present but no X-AdCP-Timestamp to bind it against replay; headers were {header_names}"
    )

    signed_message = f"{request.headers['x-adcp-timestamp']}.{request.content.decode('utf-8')}"
    expected = "sha256=" + hmac.new(_SECRET.encode("utf-8"), signed_message.encode("utf-8"), hashlib.sha256).hexdigest()

    assert request.headers["x-adcp-signature"] == expected, (
        "X-AdCP-Signature does not verify over the bytes actually POSTed — the receiver would reject this "
        f"notification. body={request.content!r}"
    )


@pytest.mark.requires_db
class TestOrderApprovalWebhookAuthentication:
    """salesagent-98t2 — the fourth sender ignores the registered auth type."""

    def test_hmac_receiver_gets_a_signed_approval_notification(self, integration_db):
        """A buyer registered as HMAC-SHA256 gets a signed order_approval_update.

        Same row, same tenant/principal/url that produces signed deliveries on
        ``protocol_webhook_service`` — so the selector must be honoured here too.

        The verification is over ``request.content``, and this payload's keys are
        emitted in construction order (``event``, ``media_buy_id``, ``status``,
        ``message``, ...) — NOT sorted, which is what both ``_canonical_body`` and
        ``adcp.sign_legacy_webhook`` produce. So this ASCII case still fails a
        sender that signed a re-ordered serialization while POSTing httpx's
        insertion-order encoding. What it CANNOT catch is the ``ensure_ascii``
        divergence; that is test 2's job.
        """
        with OrderApprovalWebhookEnv(tenant_id=_TENANT_ID, principal_id=_PRINCIPAL_ID) as env:
            _register_hmac_receiver(env, _MEDIA_BUY_ID)
            env.get_session().commit()

            request = _deliver_order_approval_notification(media_buy_id=_MEDIA_BUY_ID)

        payload = json.loads(request.content)
        assert payload["event"] == "order_approval_update"
        assert payload["status"] == "approved"

        _assert_signature_covers_the_bytes_sent(request)

    def test_non_ascii_approval_notification_is_signed_over_the_bytes_sent(self, integration_db):
        """The POSTed bytes are the signed bytes, for a payload with non-ASCII text.

        The ad server rejects the order quoting the advertiser's own name; that
        text stays in the server log, and the buyer gets fixed text in ``message``.
        The media buy id is non-ASCII and reaches the buyer in ``media_buy_id``. With a
        non-ASCII value present,
        "sign the dict, POST ``json=``" and "POST the signed bytes" diverge —
        which is precisely what the receiver-side verification detects.

        Its ``len(captured) == 1`` leg is also the regression grade for the
        detached-``SyncJob`` defect (module docstring): before that fix the failure
        notification was never sent at all, so this test reddened one leg earlier
        than its signature assertion.
        """
        gam_rejection = RuntimeError(f"Advertiser {_ADVERTISER} is not approved for programmatic guaranteed")

        with OrderApprovalWebhookEnv(tenant_id=_TENANT_ID, principal_id=_PRINCIPAL_ID) as env:
            _register_hmac_receiver(env, _NON_ASCII_MEDIA_BUY_ID)
            env.get_session().commit()

            request = _deliver_order_approval_notification(
                media_buy_id=_NON_ASCII_MEDIA_BUY_ID,
                approve_raises=gam_rejection,
            )

        payload = json.loads(request.content)
        assert payload["status"] == "failed"
        # The ad server's text is not the buyer's to read. Both checks read the DECODED
        # payload: the body is sent with ``ensure_ascii``, so the advertiser's name is
        # ``\u``-escaped in ``request.content`` and a search of the raw bytes never finds it.
        assert logged_failure_pattern(_NON_RETRYABLE_CONTEXT).fullmatch(payload["message"]), (
            f"message is not the fixed failure text with a log reference: {payload['message']!r}"
        )
        assert str(gam_rejection) not in json.dumps(payload, ensure_ascii=False), (
            f"GAM's text reached the buyer: {payload!r}"
        )
        # Fidelity: the order id survives the round trip intact, and it is non-ASCII,
        # which is what makes the byte-identity assertion below able to fail.
        assert payload["media_buy_id"] == _NON_ASCII_MEDIA_BUY_ID, f"order id mangled in transit: {payload!r}"
        assert any(ord(char) > 127 for char in payload["media_buy_id"])

        _assert_signature_covers_the_bytes_sent(request)
