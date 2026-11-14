"""Runtime: owns all long-lived resources, replaces module-level singletons."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class Runtime:
    mcp_worker: Any = None
    mcp_proxy: Any = None
    llm: Any = None
    multimodal: Any = None
    rag: Any = None
    approvals: Any = None
    config: Any = None
    background: Set[asyncio.Task] = field(default_factory=set)

    def track(self, task: asyncio.Task) -> asyncio.Task:
        if task is None:
            return task
        self.background.add(task)
        def _done(t, s=self.background):
            s.discard(t)
        task.add_done_callback(_done)
        return task

    async def shutdown(self) -> None:
        for t in list(self.background):
            if not t.done():
                t.cancel()
        if self.background:
            try:
                await asyncio.gather(*list(self.background), return_exceptions=True)
            except Exception:
                logger.exception("[runtime] gather background failed")
        self.background.clear()

        if self.mcp_worker is not None:
            try:
                await self.mcp_worker.stop()
            except Exception:
                logger.exception("[runtime] mcp_worker.stop failed")

        if self.rag is not None:
            try:
                from rag.service.lifecycle import LifecycleService  # noqa: F401
            except Exception:
                pass
            try:
                getattr(self.rag, "shutdown", lambda: None)()
            except Exception:
                logger.exception("[runtime] rag shutdown failed")

        try:
            from core.memory.mem0_layer import shutdown as mem0_shutdown
            mem0_shutdown()
        except Exception:
            logger.exception("[runtime] mem0 shutdown failed")

        try:
            from infra.observability import flush_langfuse
            flush_langfuse()
        except Exception:
            pass


_runtime: Optional[Runtime] = None


def set_runtime(r: Optional[Runtime]) -> None:
    global _runtime
    _runtime = r


def get_runtime() -> Optional[Runtime]:
    return _runtime