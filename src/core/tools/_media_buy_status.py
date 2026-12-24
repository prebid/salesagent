"""Shared persisted-status resolver for the two required read tools.

``get_media_buy_delivery`` and ``get_media_buys`` each map the persisted
``MediaBuy.status`` column onto a wire status vocabulary, refining generic
serving states against the flight window. That map + date-refinement is ONE
logical operation (CLAUDE.md DRY invariant), so it lives here once instead of
being mirrored in two modules where the copies drifted (delivery dropped
unmapped rows; list showed them).

Canonical output vocabulary — the media-buy lifecycle taxonomy plus the
delivery-only terminal ``failed``::

    pending_creatives, pending_start, active, paused, completed,
    rejected, canceled, failed

(``get-media-buy-delivery-response.json`` status enum.)
The two callers adapt this single result to their own surface:

- ``get_media_buy_delivery`` uses the canonical string directly and overlays
  the webhook-only ``reporting_delayed`` when the reporting circuit breaker is
  open.
- ``get_media_buys`` collapses ``failed`` to ``rejected`` (the lifecycle enum
  has no ``failed``) and converts to ``MediaBuyStatus``.

Both use the SAME map and the SAME date-refinement, so a buy evaluated against
the SAME reference date gets the SAME status from either tool (pinned by
``tests/unit/test_media_buy_status_consistency.py``, which feeds both a shared
reference date). The two tools do NOT always pass the same reference date in
production, though: ``get_media_buys`` refines against *today*
(``media_buy_list.py``), while ``get_media_buy_delivery`` refines against the
request's *end_date* (``media_buy_delivery.py``) — current-state vs
period-scoped. So for a serving buy near its flight boundary the two may
legitimately report different date-refined statuses; the mapping is identical,
the reference date is the buyer-visible difference.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, cast

from adcp.server.helpers import valid_actions_for_status

from src.core.database.models import PersistedMediaBuyStatus

#: The ``update_media_buy`` actions the SDK's state machine lists that THIS seller does not
#: perform, each mapped to the request field that asks for it.
#:
#: ``adcp.server.helpers.MEDIA_BUY_STATE_MACHINE`` is a reference table -- its own docstring
#: says to "inspect or extend" it -- and it lists ``add_packages`` for every pre-terminal
#: status. ``media-buy/update-media-buy-request.json`` (``/properties/new_packages``) ties
#: the advertisement to the capability: "Sellers that support mid-flight package additions
#: advertise ``add_packages`` in both ``valid_actions[]`` (deprecated) and as an entry in
#: ``available_actions[]`` (authoritative). Sellers that do not support this MUST reject
#: with ACTION_NOT_ALLOWED (preferred) or UNSUPPORTED_FEATURE (legacy)." This seller does
#: not add packages to a live buy, so it neither advertises the action nor accepts the field.
#: ONE declaration, read twice: :func:`seller_valid_actions` leaves the action out of every
#: ``valid_actions[]`` this seller emits, and ``update_media_buy`` refuses the field it maps
#: to.
UNSUPPORTED_ACTIONS: Mapping[str, str] = {"add_packages": "new_packages"}


#: Actions this seller accepts in a status and the SDK's reference table leaves out of it.
#: docs/media-buy/specification.mdx @ v3.2.7 (the ``valid_actions`` table, line 762) lists
#: ``update_packages`` for ``paused``: "`paused` | `resume`, `cancel`, `update_budget`,
#: `update_dates`, `update_packages`, `add_packages`, `sync_creatives`". The SDK's row for
#: ``paused`` stops at ``update_dates``. ``add_packages`` stays out through
#: :data:`UNSUPPORTED_ACTIONS`. ``sync_creatives`` is not added: this seller advertises it
#: for no status, ``active`` included, and that is a separate question.
SPEC_ACTIONS_THE_SDK_OMITS: Mapping[str, tuple[str, ...]] = {"paused": ("update_packages",)}


def seller_valid_actions(status: str) -> list[str]:
    """The ``valid_actions[]`` this seller advertises for a media buy in *status*.

    The SDK's state machine for the status, plus :data:`SPEC_ACTIONS_THE_SDK_OMITS`, less
    :data:`UNSUPPORTED_ACTIONS`. Every surface that emits ``valid_actions`` (create, update
    and get_media_buys) reads it here, and ``update_media_buy`` accepts exactly this set, so
    the surfaces cannot advertise or accept different sets for one buy.
    """
    actions = [*valid_actions_for_status(status), *SPEC_ACTIONS_THE_SDK_OMITS.get(status, ())]
    return [action for action in actions if action not in UNSUPPORTED_ACTIONS]


def paused_overlay(status: str, *, is_paused: bool) -> str:
    """*status* as the buyer reads it once the buy-level pause is applied.

    A buy-level pause sets ``is_paused`` and leaves the stored status as it was. A stored
    status that maps to the serving state (``active``, ``approved``, ``ready``,
    ``scheduled``) then reads ``paused``. Every other status is returned unchanged.
    :func:`resolve_canonical_status` and the state check of ``update_media_buy`` both read
    the overlay here, so get_media_buys and update_media_buy cannot disagree about a
    paused buy: get_media_buys.mdx @ v3.2.7, line 17, "Any media buy returned by
    get_media_buys MUST be reachable by every task in its valid_actions".
    """
    canonical = cast(Mapping[str, str], PERSISTED_STATUS_TO_CANONICAL).get(status, status)
    if is_paused and canonical == CANONICAL_SERVING:
        return "paused"
    return status


# Keyed by the vocabulary TYPE rather than by bare strings, so a member with no
# projection row is a missing key here rather than a value nobody notices. The
# keys are members and StrEnum members ARE their values, so every existing
# ``.get(status_string)`` lookup keeps working unchanged.
PERSISTED_STATUS_TO_CANONICAL: dict[PersistedMediaBuyStatus, str] = {
    PersistedMediaBuyStatus.ACTIVE: "active",
    PersistedMediaBuyStatus.APPROVED: "active",
    PersistedMediaBuyStatus.READY: "active",
    PersistedMediaBuyStatus.SCHEDULED: "active",
    PersistedMediaBuyStatus.PENDING_ACTIVATION: "pending_start",
    PersistedMediaBuyStatus.PAUSED: "paused",
    PersistedMediaBuyStatus.COMPLETED: "completed",
    PersistedMediaBuyStatus.REJECTED: "rejected",
    PersistedMediaBuyStatus.CANCELED: "canceled",
    PersistedMediaBuyStatus.FAILED: "failed",
    PersistedMediaBuyStatus.DRAFT: "pending_creatives",
    PersistedMediaBuyStatus.PENDING: "pending_start",
    PersistedMediaBuyStatus.PENDING_APPROVAL: "pending_start",
    PersistedMediaBuyStatus.PENDING_CREATIVES: "pending_creatives",
    PersistedMediaBuyStatus.PENDING_START: "pending_start",
}

# The complete set of values ``resolve_canonical_status`` may return, derived
# from the map so the two can never drift. Used by get_media_buy_delivery as its
# valid internal-filter vocabulary. Its equivalence to the pinned SDK
# ``MediaBuyStatus`` enum (plus the delivery-only ``failed``) is pinned by
# ``tests/unit/test_media_buy_status_consistency.py`` so an SDK bump that widens
# the lifecycle enum fails loudly instead of silently making a new status
# unfilterable.
CANONICAL_STATUSES: frozenset[str] = frozenset(PERSISTED_STATUS_TO_CANONICAL.values())


# NOTE: ``buy`` is typed ``Any`` rather than a structural Protocol because the
# ORM ``MediaBuy`` annotates its date columns ``Mapped[Date]`` (the SQLAlchemy
# type, not Python ``date``), so no Protocol matches it without first correcting
# the model annotations (out of scope here).

# Generic serving state: the persisted value that means "delivering, subject to
# the flight window". These resolve to CANONICAL_SERVING and are then
# date-refined (pending_start before flight, active within, completed after).
CANONICAL_SERVING = "active"

# Terminal / explicit lifecycle decisions. These are authoritative and are
# NEVER re-derived from flight dates — a canceled buy inside its flight window
# is canceled, not active. ``paused`` is grouped here because it is likewise an
# explicit decision, not a date-derived state.
TERMINAL_STATUSES: frozenset[str] = frozenset({"paused", "completed", "rejected", "canceled", "failed"})

# Statuses after which no further delivery data will ever arrive. A buy in one
# of these states gets its LAST notification: ``notification_type = "final"``
# and no ``next_expected_at`` (the spec pins next_expected_at as "only present
# ... when notification_type is not 'final'" — get-media-buy-delivery-response.json
# -04f59d2d5 — and promises "one final notification when the campaign
# completes" — optimization-reporting.mdx §Publisher Commitment). Derived from
# TERMINAL_STATUSES minus ``paused``: pausing is an explicit decision but the
# buy may resume and report again, so a next scheduled report is still a
# truthful promise for it.
NO_MORE_DATA_STATUSES: frozenset[str] = TERMINAL_STATUSES - {"paused"}


# Persisted ``MediaBuy.status`` -> canonical status. Written by
# media_buy_create.py, the lifecycle transitions, the status scheduler, and the
# admin blueprints. Includes the legacy aliases still resident in production
# rows so an existing buy is never dropped:
#   - "ready" / "scheduled": approved buys whose serving is purely date-gated —
#     they resolve to the generic serving state and date-refine exactly like
#     "active".
#   - "pending_activation": held un-promoted by the status scheduler until
#     creatives are approved (media_buy_status_scheduler.py), exactly like
#     "pending_start" — so it maps to "pending_start", NOT the serving state.
#     Date-refining it to "active" made a past-start buy with unapproved
#     creatives read as serving.
#   - "pending_approval" -> "pending_start" (INTERPRETATION, graded but not
# spec-mandated): has no "awaiting seller approval" wire status. Of
#     the two pre-serving states, pending_start ("ready to serve, waiting for its
#     flight date") is the closest — a buy the seller has yet to accept is not
#     "serving" and has no creatives gap to report (that is pending_creatives).
#     The literal reading of pending_start ("ready") slightly overstates an
#     awaiting-approval buy; the spec offers no better pre-serving bucket. If a
#     future spec adds an approval-queue status, revisit this row.
# The persisted->canonical projection and its value set live with the vocabulary
# in ``src.core.database.models``: mapping a persisted status to its wire word is a
# property of the vocabulary itself, not of this module's date refinement. Re-exported
# here because this module is where callers already look for them, and because
# ``resolve_canonical_status`` below is their only refinement.
def resolve_canonical_status(buy: Any, reference_date: date) -> str:
    """Resolve a media buy's canonical status from its persisted column.

    The persisted ``MediaBuy.status`` is the source of truth. A generic serving
    state ("active"/"approved" and the legacy scheduled aliases) is refined
    against the flight window; a terminal/explicit state (paused, completed,
    rejected, canceled, failed) is returned verbatim.

    An *unmapped* persisted status is REFUSED, not described. It cannot be
    interpreted: the seller stored a lifecycle state that no rule defines, so any
    reading this function invented would be a claim about the buy that nobody made.
    It surfaces as ``AdCPPersistedStateError`` — ``CONFIGURATION_ERROR`` /
    ``terminal``, because the defect is in the seller's own store and the buyer has
    no lever on it and must not auto-retry. The write door refuses the same value
    through the same coercion, so the only way one reaches here is a row that
    predates the vocabulary or was written around the repository; the status
    -normalising migration beside ``7f3a1c9e2b04`` exists to empty that set.

    (History, so the refusal is not mistaken for the old bug: the delivery copy once
    passed unknown values THROUGH, which then failed its internal-status filter and
    made even fetch-by-ID report ``MEDIA_BUY_NOT_FOUND`` for a buy that exists. The
    fix for that was never "guess a serving state" — it was to stop the value
    entering.)

    Args:
        buy: A media buy exposing ``status``, ``start_date``/``end_date``,
            optional ``start_time``/``end_time``, and ``is_paused``.
        reference_date: The date the status is evaluated against (today, or the
            request's end date).

    Returns:
        One of ``CANONICAL_STATUSES``.
    """
    # Parsed, not defaulted, and parsed through the SAME coercion the write door uses
    # (PersistedMediaBuyStatus.parse). Guessing a serving state here is what
    # previously let an undefined status reach the buyer as "active" with no
    # commitment instant — a document the pinned schema forbids. A refusal is a real
    # seller-side defect surfacing, not a case to absorb, and it now carries
    # CONFIGURATION_ERROR/terminal instead of the bare ValueError that reached the
    # buyer as VALIDATION_ERROR/correctable — advice about data the buyer does not own.
    canonical = (
        PERSISTED_STATUS_TO_CANONICAL[
            PersistedMediaBuyStatus.parse(buy.status, media_buy_id=getattr(buy, "media_buy_id", None))
        ]
        if buy.status
        else CANONICAL_SERVING
    )

    canonical = paused_overlay(canonical, is_paused=bool(getattr(buy, "is_paused", False)))
    if canonical != CANONICAL_SERVING:
        return canonical

    # Generic serving state — refine against the flight window. Prefer the precise
    # start_time/end_time when present.
    start_time = getattr(buy, "start_time", None)
    end_time = getattr(buy, "end_time", None)
    start_compare = start_time.date() if start_time else buy.start_date
    end_compare = end_time.date() if end_time else buy.end_date

    # Defensive: a serving-state buy with no resolvable flight edge cannot be
    # date-refined. This is schema-impossible on the happy path (MediaBuy
    # start_date/end_date are NOT NULL) and has no AdCP spec meaning (the media-buy
    # object carries no dates; status is always emitted from the persisted column),
    # but a corrupt/legacy row must not crash the read path with a raw TypeError
    # (`reference_date < None`). Skip refinement and return the persisted serving
    # status — the buy is still describable, satisfying the required-status contract.
    if start_compare is None or end_compare is None:
        return canonical
    if reference_date < start_compare:
        return "pending_start"
    if reference_date > end_compare:
        return "completed"
    return "active"
