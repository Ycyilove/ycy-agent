"""CompletionVerifier: pluggable artifact check + LLM 审计。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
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


_AUDIT_PROMPT = """你是任务完成度审计员。判断 Agent 是否真正完成了用户的目标。

【用户目标】
{goal}

【Agent 的最终回答】
{answer}

【已执行的关键事实（工作记忆）】
{ledger}

判据：
1. 回答是否实质性回应了目标，而不是空话/拒绝/声称完成但无证据；
2. 若目标是"生成/写入文件"，必须有对应产物证据；
3. 若目标是"查询/解释"，回答需给出实际内容。

只输出 JSON：{{"passed": true/false, "reason": "一句话理由"}}
不要输出其他文字。"""


def _extract_json(text: str) -> Optional[dict]:
    if not text or not text.strip():
        return None
    
    # 1. 预处理：去掉 markdown 代码块标记
    clean_text = text.strip()
    if clean_text.startswith("```json"):
        clean_text = clean_text[7:]
    if clean_text.endswith("```"):
        clean_text = clean_text[:-3]
    clean_text = clean_text.strip()

    # 2. 尝试直接解析
    try:
        obj = json.loads(clean_text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass

    # 3. 尝试提取第一个 {...}
    match = re.search(r'\{.*\}', clean_text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
            
    return None


class LLMCompletionVerifier:
    """LLM 主判定 + 确定性兜底。

    - 主判定交 LLM 审计（语义层"目标是否真完成"，解决跨语言/泛化）；
    - ArtifactVerifier 等确定性检查作为兜底（硬事实：文件不存在/越界优先拒绝）；
    - LLM 不可用/输出无法解析 → 回退到 deterministic 判定；
    - 正则仅用于从 LLM 输出里提取 JSON（解析兜底），不参与语义判定。
    """

    def __init__(self, llm_provider=None, deterministic=None, *, enabled=True):
        self._llm_provider = llm_provider
        self._deterministic = deterministic or ArtifactVerifier()
        self._enabled = bool(enabled) and callable(llm_provider)

    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        """同步接口：仅走确定性兜底（保持旧调用兼容）。"""
        return self._deterministic.check(ctx, last)

    async def check_async(
        self,
        ctx: RunContext,
        last: Optional[ToolOutcome],
        answer: str = "",
    ) -> tuple:
        """异步主判定：先跑确定性兜底，再交 LLM 审计。"""
        det_ok, det_reason = self._deterministic.check(ctx, last)
        # 硬事实失败（如产物文件不存在/越界）→ 直接拒绝，不劳 LLM
        if not det_ok:
            return False, det_reason
        if not self._enabled or not (answer or "").strip():
            return det_ok, det_reason

        goal = next(
            (m.content for m in ctx.messages
             if getattr(m, "role", "") == "user" and m.content
             and not m.content.startswith("[Harness]")),
            "",
        )
        try:
            ledger_text = ctx.ledger.render(max_tokens=600) if getattr(ctx, "ledger", None) else ""
        except Exception:
            ledger_text = ""

        prompt = _AUDIT_PROMPT.format(
            goal=(goal or "")[:500],
            answer=(answer or "")[:2000],
            ledger=ledger_text or "(无)",
        )

        try:
            llm = self._llm_provider() if callable(self._llm_provider) else self._llm_provider
            
            # 记录发送前的 Prompt 长度，排查是否过长
            logger.debug("[verifier] Audit prompt length: %d", len(prompt))
            
            resp = await asyncio.to_thread(llm.generate, [{"role": "user", "content": prompt}])
            
            # 详细记录原始响应结构
            logger.debug("[verifier] Raw LLM response type: %s, keys: %s", type(resp), resp.keys() if isinstance(resp, dict) else 'N/A')
            
            msg = resp.get("message", {}) if isinstance(resp, dict) else {}
            raw = msg.get("content") if isinstance(msg, dict) else ""
            raw = raw or ""
            
            # 关键：如果 raw 为空，记录更多上下文
            if not raw.strip():
                logger.warning(
                    "[verifier] LLM returned EMPTY content. Full response: %r", 
                    resp
                )
                return det_ok, det_reason

            obj = _extract_json(raw)
            if obj is None:
                logger.warning(
                    "[verifier] LLM audit output unparsable. Raw content (%d chars): %r", 
                    len(raw), raw[:300]
                )
                return det_ok, det_reason
            
            passed = bool(obj.get("passed", True))
            reason = str(obj.get("reason", ""))[:200]
            logger.info("[verifier] LLM audit passed=%s reason=%s", passed, reason)
            return passed, reason
        except Exception:
            logger.exception("[verifier] LLM audit failed; fallback to deterministic")
            return det_ok, det_reason