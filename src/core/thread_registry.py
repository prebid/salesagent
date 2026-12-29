"""Registry of named background threads, each with its stop signal, with built-in dead-thread reaping.

Consolidates the dict + lock + reaper + accessors pattern that PR #1264
duplicated across 5 sites (3 module-level services + 2 instance-level
adapters/services). Per the CLAUDE.md DRY invariant: duplicated code is a
defect — a bug fixed in one copy is missed in the others (this happened in
#1264).

Each key also owns a stop signal (a ``threading.Event``) that its worker waits on. The
registry holds it beside the thread and drops the two together, on :meth:`remove` and when a
dead thread is reaped. Three sites used to keep the signals in a parallel dict of their own;
one of them never dropped its entry, so its signals outlived their threads.

The reaper drops entries whose threads are not ``is_alive()``. A thread's
own ``finally`` block normally cleans up, but abnormal exits
(KeyboardInterrupt, SystemExit, signal-killed workers) leave dead-thread
refs that pin DB sessions, GAM clients, and result payloads. Reaping runs on
every read so dead-thread entries never leak past one observation.

Callers never see the lock; every public method takes/releases it
internally.
"""

from __future__ import annotations

import threading


class ThreadRegistry:
    """Thread-safe registry of named background threads and their stop signals that reaps dead ones."""

    def __init__(self) -> None:
        self._reg: dict[str, threading.Thread] = {}
        self._signals: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def reserve(self, key: str) -> threading.Event | None:
        """Reserve ``key`` for a thread about to start, and answer its stop signal.

        ``None`` when ``key`` is already held, by a running thread or by another reservation:
        concurrent starters for one key serialize here, and only the first gets a signal. Reserve
        before starting the thread, so a stop that races the start still lands.
        """
        self.reap_dead()
        with self._lock:
            if key in self._signals:
                return None
            signal = threading.Event()
            self._signals[key] = signal
            return signal

    def add(self, key: str, thread: threading.Thread) -> None:
        """Register ``thread`` under ``key`` (last-writer-wins), keeping the signal a reservation made."""
        with self._lock:
            self._reg[key] = thread
            self._signals.setdefault(key, threading.Event())

    def remove(self, key: str) -> None:
        """Drop ``key``'s thread and its stop signal. Idempotent — no error if missing."""
        with self._lock:
            self._reg.pop(key, None)
            self._signals.pop(key, None)

    def stop_signal(self, key: str) -> threading.Event | None:
        """The stop signal of ``key``, or None when it is not held."""
        self.reap_dead()
        with self._lock:
            return self._signals.get(key)

    def stop(self, key: str) -> bool:
        """Set ``key``'s stop signal; True if ``key`` was held. The worker stops at its next wait."""
        signal = self.stop_signal(key)
        if signal is None:
            return False
        signal.set()
        return True

    def stop_all(self) -> None:
        """Set every held key's stop signal."""
        with self._lock:
            signals = list(self._signals.values())
        for signal in signals:
            signal.set()

    def list_active(self) -> list[str]:
        """Reap dead entries, then return the live keys."""
        self.reap_dead()
        with self._lock:
            return list(self._reg.keys())

    def contains(self, key: str) -> bool:
        """Reap dead entries, then report whether ``key`` is registered."""
        self.reap_dead()
        with self._lock:
            return key in self._reg

    def get(self, key: str) -> threading.Thread | None:
        """Reap dead entries, then return the thread for ``key`` (or None).

        Mainly for callers that need to ``join()`` the underlying thread.
        """
        self.reap_dead()
        with self._lock:
            return self._reg.get(key)

    def reap_dead(self) -> None:
        """Drop the entries whose threads are dead, each with its stop signal.

        A reservation with no thread yet is kept: its thread is about to start.
        """
        with self._lock:
            dead = [key for key, t in self._reg.items() if not t.is_alive()]
            for key in dead:
                self._reg.pop(key, None)
                self._signals.pop(key, None)
