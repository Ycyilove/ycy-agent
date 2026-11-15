"""CompletionVerifier: pluggable artifact check."""
from __future__ import annotations

import logging
import os
from typing import Optional

from core.contracts import RunContext, ToolOutcome

logger = logging.getLogger(__name__)


class NullVerifier:
    """永真：不做校验，用于问答型任务。"""
    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        return True, ""


class ArtifactVerifier:
    """检查 last_outcome.artifacts 是否真实落在 workspace 内。

    规则：
        1. last 为 None → 允许（纯问答，没跑工具）
        2. last.artifacts 为空 → 允许（工具跑了但没产物，如 read_file）
        3. 有 artifacts → 每个 artifact：
           - path 在 ctx.workspace 内（realpath 前缀匹配）
           - mtime > ctx.start_time（任务开始后生成；start_time=0 时跳过）
           - size > 0
           任一不满足 → (False, reason)
    """

    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        if last is None:
            return True, ""
        artifacts = getattr(last, "artifacts", None) or ()
        if not artifacts:
            return True, ""

        workspace = tuple(getattr(ctx, "workspace", None) or ())
        if not workspace:
            return True, ""

        real_ws = []
        for w in workspace:
            try:
                real_ws.append(os.path.realpath(w))
            except Exception:
                continue
        if not real_ws:
            return True, ""

        start_time = getattr(ctx, "started_at", 0.0) or 0.0

        for i, art in enumerate(artifacts):
            path = getattr(art, "path", "") or ""
            if not path:
                continue
            try:
                real = os.path.realpath(path)
            except Exception:
                return False, f"artifact[{i}] path 无法 realpath: {path}"

            in_ws = any(
                real == w or real.startswith(w + os.sep)
                for w in real_ws
            )
            if not in_ws:
                return False, f"artifact[{i}] 不在 workspace 内: {path}"

            try:
                st = os.stat(real)
            except FileNotFoundError:
                return False, f"artifact[{i}] 文件不存在: {path}（LLM 声称生成但实际没写）"
            except Exception as e:
                return False, f"artifact[{i}] stat 失败: {e}"

            if st.st_size <= 0:
                return False, f"artifact[{i}] 文件大小为 0: {path}"

            if start_time > 0 and st.st_mtime < start_time - 1.0:
                return False, (
                    f"artifact[{i}] mtime 早于任务开始（{st.st_mtime:.0f} < {start_time:.0f}）: {path}"
                )

        return True, ""