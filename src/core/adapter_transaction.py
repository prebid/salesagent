"""Bind vendor rollback and deferred effects to their owning seller transaction."""

import asyncio
from builtins import BaseExceptionGroup
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event

from src.core.exceptions import AdCPInternalError

_rollbacks: ContextVar[list[Callable[[], object]] | None] = ContextVar("adapter_rollbacks", default=None)
_commit_effect: ContextVar[Callable[[Callable[[], None]], None] | None] = ContextVar(
    "adapter_commit_effect", default=None
)


_stop_signal: ContextVar[Event | None] = ContextVar("adapter_stop_signal", default=None)


class VendorOperationCancelled(Exception):
    """An operation stopped at a cancellable point before its next vendor write."""


def vendor_stop_signal() -> Event:
    """Expose the owning operation's cancellation to a blocking vendor call."""
    return _stop_signal.get() or Event()


async def run_vendor_operation(operation: Callable[[], object]) -> None:
    """Join the vendor call before letting cancellation unwind the seller transaction."""
    signal = Event()

    def invoke() -> None:
        if signal.is_set():
            raise VendorOperationCancelled()
        token = _stop_signal.set(signal)
        try:
            operation()
        finally:
            _stop_signal.reset(token)

    worker = asyncio.create_task(asyncio.to_thread(invoke))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        signal.set()
        # A SOAP call already on the wire can still succeed and register its undo.
        # Even repeated task cancellations must not let seller rollback race that handoff.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except (asyncio.CancelledError, VendorOperationCancelled):
                continue
        if not worker.cancelled() and not isinstance(worker.exception(), VendorOperationCancelled):
            worker.result()
        raise


@contextmanager
def vendor_commit_scope(defer: Callable[[Callable[[], None]], None]) -> Iterator[None]:
    """Route executor effects to the same seller transaction that persists its placement."""
    token = _commit_effect.set(defer)
    try:
        yield
    finally:
        _commit_effect.reset(token)


def register_vendor_after_commit(effect: Callable[[], None]) -> None:
    """Only seller-owned executions may start a job that needs committed seller data."""
    defer = _commit_effect.get()
    if defer is not None:
        defer(effect)


def register_vendor_rollback(undo: Callable[[], object]) -> None:
    """An executor hands off undo only after its own atomic operation succeeds."""
    callbacks = _rollbacks.get()
    if callbacks is not None:
        callbacks.append(undo)


@contextmanager
def vendor_transaction() -> Iterator[None]:
    """Restore in reverse write order, retaining every failure if multiple restores fail."""
    callbacks: list[Callable[[], object]] = []
    token = _rollbacks.set(callbacks)
    try:
        yield
    except BaseException as original:
        causes: list[BaseException] = [original]
        for undo in reversed(callbacks):
            try:
                undo()
            except BaseException as restoration:
                causes.append(restoration)
        if len(causes) == 1:
            raise
        failed = BaseExceptionGroup("Adapter transaction rollback failed", causes)
    else:
        return
    finally:
        _rollbacks.reset(token)
    if isinstance(failed, Exception):
        raise AdCPInternalError(internal_detail=failed) from failed
    raise failed


@contextmanager
def vendor_rollback_scope() -> Iterator[Callable[[], None]]:
    """Keep operation undo for the seller transaction, unless core explicitly cancels it.

    The returned callable discards only this scope's registrations. A database
    failure leaves them intact for the owning vendor_transaction; a later-owner
    booking failure instead uses the public cancellation interface.
    """
    parent = _rollbacks.get()
    callbacks: list[Callable[[], object]] = []
    token = _rollbacks.set(callbacks)
    try:
        yield callbacks.clear
    finally:
        _rollbacks.reset(token)
        if parent is not None:
            parent.extend(callbacks)
