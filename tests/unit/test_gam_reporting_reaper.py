"""Regression tests for dead-thread reaping in GAMReportingManager.

GAMReportingManager carries a ThreadRegistry (``_active_reports``) that holds each
reporting thread and its stop signal. Lower volume than the simulator (one entry
per active media-buy report, long-lived) but subject to the same
KeyboardInterrupt / SystemExit failure modes that bypass the ``finally``
block (PR #1264 deferred fix). That a reaped thread's stop signal goes with it
is the registry's own rule, graded in ``tests/unit/test_thread_registry.py``.

Mirrors ``tests/unit/test_delivery_simulator_reaper.py``.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

from src.adapters.gam.managers.reporting import GAMReportingManager

from ._thread_registry_helpers import dead_thread, live_thread, release


def _manager() -> GAMReportingManager:
    """A GAMReportingManager with stub deps (constructor only stores them)."""
    return GAMReportingManager(gam_client=MagicMock(), config={})


def _poison(mgr: GAMReportingManager, key: str, thread: threading.Thread) -> threading.Event:
    """Register a thread with its stop signal, as production does."""
    signal = mgr._active_reports.reserve(key)
    assert signal is not None
    mgr._active_reports.add(key, thread)
    return signal


def test_dead_report_thread_reaped_on_read():
    """A dead _active_reports entry is dropped on the next registry read."""
    mgr = _manager()
    _poison(mgr, "buy_dead", dead_thread())

    assert mgr._active_reports.contains("buy_dead") is False
    assert mgr._active_reports.list_active() == []


def test_live_report_thread_survives_reap():
    """A live reporting entry survives reaping."""
    mgr = _manager()
    t, ev = live_thread()
    try:
        _poison(mgr, "buy_live", t)
        assert mgr._active_reports.contains("buy_live") is True
        assert mgr._active_reports.list_active() == ["buy_live"]
    finally:
        release(t, ev)


def test_mixed_state_only_dead_reaped():
    """Mixed live/dead registry: only dead entries are reaped."""
    mgr = _manager()
    live1, ev1 = live_thread()
    live2, ev2 = live_thread()
    try:
        _poison(mgr, "a_live", live1)
        _poison(mgr, "b_dead", dead_thread())
        _poison(mgr, "c_live", live2)
        _poison(mgr, "d_dead", dead_thread())

        assert set(mgr._active_reports.list_active()) == {"a_live", "c_live"}
    finally:
        release(live1, ev1)
        release(live2, ev2)
