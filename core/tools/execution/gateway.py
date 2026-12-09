"""ExecutionGateway: unique execution entry. Plan A: approval orchestrated by Engine."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Protocol, TYPE_CHECKING

from core.contracts import (
    ToolIntent, ToolOutcome, ToolStatus,
    PolicyDecisionKind, ApprovalGrant, ApprovalCoordinator,
    PolicyEvaluator,
)

if TYPE_CHECKING:
    from core.contracts import RunContext

logger = logging.getLogger(__name__)


class ToolInvoker(Protocol):
    async def invoke(self, intent: ToolIntent, ctx: "RunContext") -> ToolOutcome: ...


def _offload_if_large(
    outcome: ToolOutcome,
    ctx: "RunContext",
    *,
    max_inline_tokens: int = 4000,
) -> ToolOutcome:
    """回答层工具化补读：大结果落盘 + 返回 result_id/handle 摘要。

    成功结果若超过 token 预算，完整 payload 卸载到磁盘，rendered 替换为
    "句柄 + 摘要 + 补读指引"，让 LLM 在后续步骤可用 read_tool_result 按需
    分页补读，根治"压缩丢内容 / 截断后 LLM 误判无数据"。
    """
    if not outcome.success or outcome.result is None:
        return outcome
    try:
        from core.task.tool_result_store import build_handle_summary
        summary = build_handle_summary(
            ctx.task_id, ctx.step_index, outcome.intent.name, outcome.result,
            max_inline_tokens=max_inline_tokens,
        )
    except Exception:
        logger.exception("[gateway] offload check failed")
        return outcome
    if summary.get("inline"):
        return outcome

    result_id = summary.get("result_id") or ""
    handle_path = summary.get("handle_path") or ""
    payload = summary.get("summary")
    lines = [
        f"📦 工具 [{outcome.intent.name}] 结果过大，已卸载到磁盘（完整内容未丢失）。",
        f"- result_id: {result_id}",
        f"- handle_path: {handle_path}",
    ]
    if payload:
        try:
            import json as _json
            lines.append("- 内容摘要：\n" + _json.dumps(payload, ensure_ascii=False)[:1200])
        except Exception:
            lines.append(f"- 内容摘要：{str(payload)[:800]}")
    lines.append(
        "**如需完整内容，调用 `read_tool_result(result_id=...)` 分页读取**"
        "（search_knowledge 可按 filename / chunk_index 分页）。"
        "不要因为这里只有摘要就认为工具失败或无数据。"
    )
    rendered = "\n".join(lines)
    logger.info(
        "[gateway] offloaded large result: tool=%s task=%s result_id=%s",
        outcome.intent.name, ctx.task_id, result_id,
    )
    return ToolOutcome(
        intent=outcome.intent,
        status=outcome.status,
        result=outcome.result,
        error=outcome.error,
        execution_time=outcome.execution_time,
        artifacts=outcome.artifacts,
        approval_id=outcome.approval_id,
        rendered=rendered,
    )


def _render(outcome: ToolOutcome, available_tools=None) -> ToolOutcome:
    if outcome.rendered is not None:
        return outcome
    try:
        from tools.core.format import format_outcome
        text = format_outcome(outcome, available_tools=available_tools)
    except Exception:
        logger.exception("[gateway] render failed: %s", outcome.intent.name)
        text = None
    if text is None:
        return outcome
    return ToolOutcome(
        intent=outcome.intent,
        status=outcome.status,
        result=outcome.result,
        error=outcome.error,
        execution_time=outcome.execution_time,
        artifacts=outcome.artifacts,
        approval_id=outcome.approval_id,
        rendered=text,
    )


class ExecutionGateway:
    def __init__(
        self,
        policy: PolicyEvaluator,
        approvals: ApprovalCoordinator,
        invoker: ToolInvoker,
        step_timeout: float = 120.0,
        tool_names_provider=None,
    ):
        self._policy = policy
        self._approvals = approvals
        self._invoker = invoker
        self._timeout = step_timeout
        self._tool_names_provider = tool_names_provider
        self._cached_tool_names = None

    def _available_tool_names(self):
        if self._cached_tool_names is not None:
            return self._cached_tool_names
        if self._tool_names_provider is None:
            return None
        try:
            names = list(self._tool_names_provider())
        except Exception:
            logger.exception("[gateway] tool_names_provider failed")
            names = None
        self._cached_tool_names = names
        return names

    async def execute(
        self,
        intent: ToolIntent,
        ctx: "RunContext",
        grant: ApprovalGrant = None,
    ) -> ToolOutcome:
        start = time.time()
        try:
            decision = self._policy.evaluate(intent, ctx)
        except Exception as exc:
            logger.exception("[gateway] policy evaluate failed")
            return _render(ToolOutcome(
                intent, ToolStatus.FAILED,
                error=f"policy evaluate failed: {exc}",
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if decision.kind is PolicyDecisionKind.DENY:
            return _render(ToolOutcome(
                intent, ToolStatus.DENIED,
                error=decision.reason,
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if decision.kind is PolicyDecisionKind.ASK and grant is None:
            return _render(ToolOutcome(
                intent, ToolStatus.NEEDS_APPROVAL,
                error=decision.reason,
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if grant is not None:
            try:
                ok = await self._approvals.validate_grant(grant, intent, ctx)
            except Exception as exc:
                logger.exception("[gateway] validate_grant failed")
                return _render(ToolOutcome(
                    intent, ToolStatus.DENIED,
                    error=f"validate_grant failed: {exc}",
                    execution_time=time.time() - start,
                ), self._available_tool_names())
            if not ok:
                return _render(ToolOutcome(
                    intent, ToolStatus.DENIED,
                    error="approval grant mismatch (task/session/params)",
                    execution_time=time.time() - start,
                ), self._available_tool_names())

        try:
            outcome = await asyncio.wait_for(
                self._invoker.invoke(intent, ctx),
                timeout=self._timeout,
            )
        except asyncio.TimeoutError:
            return _render(ToolOutcome(
                intent, ToolStatus.TIMEOUT,
                error="tool timeout",
                execution_time=time.time() - start,
            ), self._available_tool_names())
        except Exception as exc:
            logger.exception("[gateway] invoker failed: %s", intent.name)
            return _render(ToolOutcome(
                intent, ToolStatus.FAILED,
                error=f"invoker failed: {exc}",
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if outcome.execution_time <= 0:
            outcome = ToolOutcome(
                intent=outcome.intent,
                status=outcome.status,
                result=outcome.result,
                error=outcome.error,
                execution_time=time.time() - start,
                artifacts=outcome.artifacts,
                approval_id=outcome.approval_id,
                rendered=outcome.rendered,
            )
        # 大结果卸载：让 LLM 可用 read_tool_result 补读完整内容
        if ctx is not None:
            outcome = _offload_if_large(outcome, ctx)
        return _render(outcome, self._available_tool_names())