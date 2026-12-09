"""MCP 连接生命周期的 worker。

问题：
    mcp SDK 的 stdio/sse 客户端使用 anyio task group。
    它们的 __aenter__ 和 __aexit__ 必须在同一个 asyncio task 里，
    否则抛 "Attempted to exit cancel scope in a different task"。

方案：
    启动一个常驻 task，所有 connect/disconnect/discover/refresh/close/start
    都通过消息队列路由到这个 task 执行。
    连接从建立到关闭的整个生命周期都在同一个 task 里。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


class MCPWorker:
    """常驻 task + 消息队列，串行执行 manager 的有状态异步方法。"""

    def __init__(self, manager: Any):
        self.manager = manager
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._task: asyncio.Task | None = None
        self._ready = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="mcp-worker")
        await self._ready.wait()

    async def _run(self) -> None:
        self._ready.set()
        while True:
            op, args, kwargs, future = await self._queue.get()
            if op == "__stop__":
                try:
                    await self.manager.close()
                except Exception as e:
                    # anyio task group 跨 task 退出的 RuntimeError 是已知问题，降级为 warning
                    logger.warning(
                        "[dsh][mcp] manager.close() raised (ignored): %r", e
                    )
                if not future.done():
                    future.set_result(None)   # 无论 close 成败都 set_result
                return
            try:
                method = getattr(self.manager, op)
                # 不能在这里用 asyncio.wait_for 取消：manager 的
                # connect/discover/close 内部持有 anyio task group，
                # 外部取消会让 cancel scope 在错误 task 退出。
                # 各操作已有自己的超时（ClientSession read_timeout /
                # wait_for(call_timeout) / disconnect 5s）。
                result = await method(*args, **kwargs)
                if not future.done():
                    future.set_result(result)
            except Exception as e:
                if not future.done():
                    future.set_exception(e)

    async def call(self, op: str, *args: Any, **kwargs: Any) -> Any:
        if self._task is None or self._task.done():
            raise RuntimeError("MCP worker 未运行")
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        try:
            await asyncio.wait_for(
                self._queue.put((op, args, kwargs, future)),
                timeout=5.0,
            )
        except asyncio.TimeoutError:
            raise RuntimeError("MCP worker 队列已满，请稍后重试")
        return await future

    async def stop(self) -> None:
        if self._task is None:
            return

        # 1) 发 __stop__ 让 worker 自己 close 所有连接。
        #    硬超时 30s，给 close 足够时间（disconnect 并发 5s/个）。
        #    用 _queue.put 直接，不调 self.call（避免 done() 竞态）。
        try:
            future = asyncio.get_running_loop().create_future()
            await asyncio.wait_for(
                self._queue.put(("__stop__", (), {}, future)),
                timeout=5.0,
            )
            await asyncio.wait_for(future, timeout=30.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker stop: __stop__ did not complete in 30s, "
                "forcing cancel"
            )
        except Exception:
            logger.exception("停止 MCP worker 失败")

        # 2) 等 worker task 退出，硬超时 10s。
        try:
            await asyncio.wait_for(self._task, timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker task did not exit in 10s, cancelling"
            )
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception) as e:
            logger.warning("[dsh][mcp] worker task 退出异常（忽略）: %r", e)

        self._task = None
        await asyncio.sleep(0)

class MCPManagerProxy:
    """MCPClientManager 的代理。

    - connect / discover / disconnect / refresh / close / start 走 worker task
    - 其余同步方法、属性直接转发给真 manager
    - call_tool / read_resource 不走 worker（它们不涉及 task group 进出）
    """

    _WORKER_METHODS = frozenset({
        "connect",
        "discover",
        "disconnect",
        "refresh",
        "close",
        "start",
    })

    def __init__(self, worker: MCPWorker, manager: Any):
        object.__setattr__(self, "_worker", worker)
        object.__setattr__(self, "_manager", manager)

    def __getattr__(self, name: str) -> Any:
        if name in self._WORKER_METHODS:
            async def _call(*args: Any, **kwargs: Any) -> Any:
                return await self._worker.call(name, *args, **kwargs)
            return _call
        return getattr(self._manager, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._manager, name, value)