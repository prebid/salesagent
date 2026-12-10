"""Async registry calls can complete inside the event loop used by MCP."""

import asyncio

import pytest

from src.core.validation_helpers import run_async_in_sync_context


class TestRunAsyncInSyncContext:
    """Test the run_async_in_sync_context helper function."""

    async def sample_async_function(self):
        """Sample async function for testing."""
        await asyncio.sleep(0.001)
        return "async_result"

    def test_run_async_outside_event_loop(self):
        """Test running async function when no event loop exists (sync context)."""
        result = run_async_in_sync_context(self.sample_async_function())
        assert result == "async_result"

    @pytest.mark.asyncio
    async def test_run_async_inside_event_loop(self):
        """Test running async function when already inside event loop (FastMCP context).

        This is the scenario that was failing before the fix:
        - FastMCP runs tools in an async context
        - sync_creatives was calling asyncio.run() directly
        - This caused: "asyncio.run() cannot be called from a running event loop"
        """
        result = run_async_in_sync_context(self.sample_async_function())
        assert result == "async_result"

    @pytest.mark.asyncio
    async def test_multiple_sequential_calls(self):
        """Test that multiple sequential calls work correctly."""
        result1 = run_async_in_sync_context(self.sample_async_function())
        result2 = run_async_in_sync_context(self.sample_async_function())
        result3 = run_async_in_sync_context(self.sample_async_function())

        assert result1 == "async_result"
        assert result2 == "async_result"
        assert result3 == "async_result"

    @pytest.mark.asyncio
    async def test_coroutine_raised_runtimeerror_propagates_in_async_context(self):
        """A RuntimeError raised BY the coroutine must propagate unmangled.

        : the helper wraps BOTH the get_running_loop() probe AND
        the thread-pool execution in one try. When a running loop exists, a
        coroutine-raised RuntimeError (e.g. httpx/anyio 'Event loop is closed')
        re-raises out of future.result() INSIDE that try, is misread as
        "no running loop", and the already-CONSUMED coroutine is re-run on a
        fresh loop — surfacing as 'cannot reuse already awaited coroutine'
        instead of the real error (which downstream degrades to a terminal
        CREATIVE_REJECTED).
        """

        async def boom():
            raise RuntimeError("Event loop is closed")

        with pytest.raises(RuntimeError, match="Event loop is closed"):
            run_async_in_sync_context(boom())

    def test_coroutine_raised_runtimeerror_propagates_in_sync_context(self):
        """Same contract without a running loop (guards both branches)."""

        async def boom():
            raise RuntimeError("Event loop is closed")

        with pytest.raises(RuntimeError, match="Event loop is closed"):
            run_async_in_sync_context(boom())
