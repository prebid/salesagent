"""Flight dates counted from today, for fixtures whose status the seller derives from the clock.

A stored buy's status is read against today: a flight that has ended is ``completed``, one that
has not started is ``pending_start``. A fixture that writes fixed dates therefore changes status
the day the calendar passes them. Tests that pin the clock, or grade a literal period, keep
literal dates.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta


def days_from_today(days: int) -> date:
    """The UTC date *days* after today, or before it when *days* is negative."""
    return datetime.now(UTC).date() + timedelta(days=days)
