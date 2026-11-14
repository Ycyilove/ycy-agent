"""StepRecorder: single persistence point for task steps."""
from __future__ import annotations

import logging

from core.contracts import RunContext

logger = logging.getLogger(__name__)


class StepRecorder:
    def __init__(self, session_provider=None):
        self._session = session_provider

    def record(self, ctx: RunContext, step: dict) -> dict:
        if self._session is None:
            return step
        try:
            memory = self._session()
            if hasattr(memory, "upsert_step"):
                memory.upsert_step(ctx.task_id, step)
        except Exception:
            logger.exception("[recorder] persist step failed")
        return step

    def persist_status(self, ctx: RunContext, status: str) -> None:
        if self._session is None:
            return
        try:
            memory = self._session()
            if hasattr(memory, "update_task"):
                memory.update_task(ctx.task_id, status=status)
        except Exception:
            logger.exception("[recorder] persist status failed")

    def persist_snapshot(self, ctx: RunContext) -> None:
        if self._session is None:
            return
        try:
            memory = self._session()
            if hasattr(memory, "update_task_snapshot"):
                memory.update_task_snapshot(ctx.task_id, ctx.snapshot())
        except Exception:
            logger.exception("[recorder] persist snapshot failed")