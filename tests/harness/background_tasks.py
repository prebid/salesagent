"""A dispatch returns only after the background work its request started has finished.

Production starts some of a request's side effects as fire-and-forget tasks on the
running loop: a completed workflow step's webhook (``ContextManager._send_push_notifications``)
is one, pinned by :func:`src.core.async_utils.pin_task`. On a server the loop outlives the
request, so the task finishes after the response. In the harness the loop is the
dispatch's own (``asyncio.run`` or a ``TestClient`` portal), and closing it cancels
every task still pending. A send still in its TLS handshake when the response came back
was cancelled there and never reached the origin, so a test that counts deliveries saw
none, depending on load.

Every harness dispatch therefore settles the pinned tasks on its loop before the loop
closes: :func:`settle_pinned_tasks` at the end of a coroutine run with ``asyncio.run``,
and :class:`SettlingTestClient` after each request through a ``TestClient``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator
from typing import Any

from starlette.testclient import TestClient

from src.core import async_utils


async def settle_pinned_tasks() -> None:
    """Wait until no pinned task on the running loop is pending.

    Repeats because a task can pin another as it finishes. A task's own failure is
    not raised here: its ``on_done`` callback logs it, as on a server.
    """
    loop = asyncio.get_running_loop()
    while pending := [task for task in async_utils._pinned_tasks if task.get_loop() is loop and not task.done()]:
        await asyncio.gather(*pending, return_exceptions=True)


class SettlingTestClient(TestClient):
    """A ``TestClient`` whose portal settles the pinned tasks after every request.

    ``_portal_factory`` is the one place Starlette opens or reuses the portal a request
    runs on, whether the client is entered (one portal for its lifetime) or not (a
    portal per request, closed with the request).
    """

    @contextlib.contextmanager
    def _portal_factory(self) -> Generator[Any, None, None]:
        with super()._portal_factory() as portal:
            yield portal
            portal.call(settle_pinned_tasks)
