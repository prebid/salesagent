"""Regression tests for dead-thread reaping in DeliverySimulator.

DeliverySimulator carries a ThreadRegistry (``_active_simulations``) that holds
each simulation thread and its stop signal. Before #1264's deferred fixes,
abnormal thread exits (KeyboardInterrupt / SystemExit / signal-killed) left
dead-thread refs that pinned DB sessions and webhook payloads (memory-leak
triage).

These tests pin the reaping directly on a real ``DeliverySimulator`` instance.
That a reaped thread's stop signal goes with it is the registry's own rule,
graded in ``tests/unit/test_thread_registry.py``. Mirrors
``tests/unit/test_background_sync_reaper.py`` structure.
"""

from __future__ import annotations

import threading

from src.services.delivery_simulator import DeliverySimulator

from ._thread_registry_helpers import dead_thread as _dead_thread
from ._thread_registry_helpers import live_thread as _live_thread
from ._thread_registry_helpers import release as _release


def _poison(sim: DeliverySimulator, key: str, thread: threading.Thread) -> threading.Event:
    """Register a thread with its stop signal, as production does."""
    signal = sim._active_simulations.reserve(key)
    assert signal is not None
    sim._active_simulations.add(key, thread)
    return signal


def test_dead_simulation_thread_reaped_on_read():
    """A dead _active_simulations entry is dropped on the next registry read."""
    sim = DeliverySimulator()
    _poison(sim, "buy_dead", _dead_thread())

    assert sim._active_simulations.contains("buy_dead") is False
    assert sim._active_simulations.list_active() == []


def test_live_simulation_thread_survives_reap():
    """A live simulation entry survives reaping."""
    sim = DeliverySimulator()
    t, release = _live_thread()
    try:
        _poison(sim, "buy_live", t)
        assert sim._active_simulations.contains("buy_live") is True
        assert sim._active_simulations.list_active() == ["buy_live"]
    finally:
        _release(t, release)


def test_mixed_state_only_dead_reaped():
    """Mixed live/dead registry: only dead entries are reaped."""
    sim = DeliverySimulator()
    live1, r1 = _live_thread()
    live2, r2 = _live_thread()
    try:
        _poison(sim, "a_live", live1)
        _poison(sim, "b_dead", _dead_thread())
        _poison(sim, "c_live", live2)
        _poison(sim, "d_dead", _dead_thread())

        assert set(sim._active_simulations.list_active()) == {"a_live", "c_live"}
    finally:
        _release(live1, r1)
        _release(live2, r2)
