"""Unified ToolInvoker: builtin + MCP in one path. No gateway, no approval here."""
from __future__ import annotations

import inspect
import logging
import os
import time
from typing import Any, Tuple

from core.contracts import ToolIntent, ToolOutcome, ToolStatus, RunContext

logger = logging.getLogger(__name__)

_PATH_KEYS = ("file_path", "output_path", "new_path", "output", "path")


def _extract_artifacts(result: Any) -> Tuple[Any, ...]:
    try:
        from tools.types import Artifact
    except Exception:
        return ()
    artifacts = []
    if not isinstance(result, dict):
        return ()
    path = None
    for k in _PATH_KEYS:
        v = result.get(k)
        if isinstance(v, str) and v.strip():
            path = v.strip()
            break
    if path:
        try:
            if os.path.isfile(path):
                size = os.path.getsize(path)
                artifacts.append(Artifact(
                    path=os.path.abspath(path),
                    size=size,
                    mime="",
                    is_truncated=bool(result.get("truncated")),
                    content_preview="",
                ))
        except Exception:
            pass
    if result.get("truncated") or result.get("is_preview"):
        artifacts.append(Artifact(
            path=path or "",
            size=0,
            mime="",
            is_truncated=True,
            content_preview="",
        ))
    return tuple(artifacts)


class RegistryToolInvoker:
    def __init__(self, registry_provider, mcp_manager_provider=None):
        self._registry_provider = registry_provider
        self._mcp_provider = mcp_manager_provider

    def _registry(self):
        return self._registry_provider() if self._registry_provider else None

    def _mcp(self):
        return self._mcp_provider() if self._mcp_provider else None

    async def invoke(self, intent: ToolIntent, ctx: RunContext) -> ToolOutcome:
        start = time.time()
        name = intent.name
        params = dict(intent.params or {})
        reg = self._registry()
        fn = reg.get_tool(name) if reg else None
        if fn is not None:
            try:
                raw = fn(**params)
                if inspect.isawaitable(raw):
                    raw = await raw
            except TypeError as exc:
                try:
                    accepted = list(inspect.signature(fn).parameters.keys())
                except Exception:
                    accepted = []
                return ToolOutcome(
                    intent, ToolStatus.FAILED,
                    error=f"bad arguments: {exc}; accepted={accepted}",
                    execution_time=time.time() - start,
                )
            except Exception as exc:
                logger.exception("[invoker] builtin failed: %s", name)
                return ToolOutcome(
                    intent, ToolStatus.FAILED, error=str(exc),
                    execution_time=time.time() - start,
                )
            return self._wrap(intent, raw, start)
        mcp = self._mcp()
        if name.startswith("mcp__") and mcp is not None:
            try:
                payload = await mcp.call_tool(name, params)
            except Exception as exc:
                logger.exception("[invoker] mcp failed: %s", name)
                return ToolOutcome(
                    intent, ToolStatus.FAILED, error=str(exc),
                    execution_time=time.time() - start,
                )
            return self._wrap(intent, payload, start)
        return ToolOutcome(
            intent, ToolStatus.FAILED, error=f"tool not found: {name}",
            execution_time=time.time() - start,
        )

    @staticmethod
    def _wrap(intent: ToolIntent, raw: Any, start: float) -> ToolOutcome:
        success = True
        error = None
        if isinstance(raw, dict):
            if "success" in raw:
                success = bool(raw["success"])
                error = None if success else raw.get("error")
            elif raw.get("error"):
                success = False
                error = str(raw["error"])
            else:
                sc = raw.get("structuredContent")
                if isinstance(sc, dict) and sc.get("error"):
                    success = False
                    error = str(sc["error"])
        artifacts = _extract_artifacts(raw)
        return ToolOutcome(
            intent,
            ToolStatus.SUCCESS if success else ToolStatus.FAILED,
            result=raw, error=error,
            execution_time=time.time() - start,
            artifacts=artifacts,
        )