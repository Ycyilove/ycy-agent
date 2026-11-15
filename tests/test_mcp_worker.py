"""T6: MCP worker 竞态 + 超时单测。"""
from __future__ import annotations

import asyncio

import pytest

from mcp_client.worker import MCPWorker


class FakeManager:
    def __init__(self, close_delay=0.0, close_raises=None):
        self._close_delay = close_delay
        self._close_raises = close_raises
        self.closed = False

    async def close(self):
        if self._close_delay > 0:
            await asyncio.sleep(self._close_delay)
        if self._close_raises:
            raise self._close_raises
        self.closed = True


class TestWorkerStop:
    def test_stop_clean(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            assert mgr.closed is True
            assert w._task is None
        asyncio.run(run())

    def test_stop_close_raises(self):
        async def run():
            mgr = FakeManager(close_raises=RuntimeError("boom"))
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            assert w._task is None
        asyncio.run(run())

    def test_stop_after_stop(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            await w.stop()  # 第二次 stop 应直接 return
            assert w._task is None
        asyncio.run(run())

    def test_stop_not_started(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.stop()  # 未 start，直接 return
            assert w._task is None
        asyncio.run(run())

    def test_call_when_stopped_raises(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            with pytest.raises(RuntimeError, match="未运行"):
                await w.call("close")
        asyncio.run(run())


class TestWorkerCall:
    def test_call_ok(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            result = await w.call("close")
            assert result is None
            await w.stop()
        asyncio.run(run())