"""TaskEngine：单一状态机。

依赖注入：decider、executor、recorder、verifier。
审批编排由 Executor 负责；engine 只做状态流转。
"""
from __future__ import annotations

import logging
import uuid
from typing import AsyncIterator, Optional

from core.contracts import (
    RunContext, TaskStatus, ToolIntent, ToolOutcome, ToolStatus,
    PendingTool, ChatMessage,
    TaskStartedEvent, StepEvent, AnswerEvent, DoneEvent, ErrorEvent,
    ApprovalRequiredEvent, ToolStartEvent, ToolResultEvent,
    ThinkingEvent, FileLogEvent, TrashEvent,
)

logger = logging.getLogger(__name__)

_PATH_KEYS = ("file_path", "old_path", "directory", "path", "output_path", "output_dir")


def _tool_path(params: dict) -> Optional[str]:
    for k in _PATH_KEYS:
        v = (params or {}).get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _make_step(step_id: str, label: str, status: str, kind: str = "think", **extra) -> dict:
    return {"id": step_id, "label": label, "status": status, "kind": kind, **extra}


class TaskEngine:
    def __init__(self, decider, executor, recorder, verifier, max_steps: int = 15):
        self._decider = decider
        self._executor = executor
        self._recorder = recorder
        self._verifier = verifier
        self._max_steps = max_steps  # 仅兜底；优先 ctx.budget.max_steps

    # ────────── 入口 ──────────

    async def run(self, ctx: RunContext, is_resume: bool = False) -> AsyncIterator[object]:
        if not is_resume:
            yield TaskStartedEvent(
                task_id=ctx.task_id, session_id=ctx.session_id, turn_id=ctx.turn_id,
            )
            async for evt in self._emit_user_step(ctx):
                yield evt
            async for evt in self._emit_analysis_step(ctx):
                yield evt

        try:
            self._decider.reset_repeat_guard()
        except Exception:
            pass

        max_steps = getattr(getattr(ctx, "budget", None), "max_steps", 0) or self._max_steps
        while ctx.step_index < max_steps:
            ctx.step_index += 1
            decision = await self._decide(ctx)
            if decision is None:
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind="llm_failed", message="decision failed")
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="llm_failed")
                return

            kind = decision.get("kind")
            if kind == "error":
                stop = decision.get("stop_reason", "error")
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind=stop, message=decision.get("message", ""))
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason=stop)
                return

            if kind == "answer":
                async for evt in self._handle_answer(ctx, decision):
                    yield evt
                return

            if kind != "tool_calls":
                self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
                yield ErrorEvent(kind="unknown_decision", message=str(kind))
                yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="unknown_decision")
                return

            async for evt in self._handle_tool_calls(ctx, decision):
                yield evt
                if isinstance(evt, ApprovalRequiredEvent):
                    return
                if isinstance(evt, DoneEvent):
                    return

        self._recorder.persist_status(ctx, TaskStatus.DONE.value)
        yield DoneEvent(task_status=TaskStatus.DONE.value, stop_reason="max_steps")

    async def resume(self, ctx: RunContext, grant) -> AsyncIterator[object]:
        if ctx.pending is None:
            self._recorder.persist_status(ctx, TaskStatus.FAILED.value)
            yield ErrorEvent(kind="no_pending", message="no pending tool")
            yield DoneEvent(task_status=TaskStatus.FAILED.value, stop_reason="no_pending")
            return
        intent = ctx.pending.intent
        step_id = ctx.pending.step_id or f"{ctx.task_id}:{ctx.step_index}:tool:{intent.call_id}"
        start_step = _make_step(
            step_id, f"Tool: {intent.name}", "running", "action",
            path=_tool_path(dict(intent.params or {})),
        )
        self._recorder.record(ctx, start_step)
        yield StepEvent(step=start_step)
        outcome = await self._executor.execute(intent, ctx, grant=grant)
        ctx.pending = None
        done_status = "done" if outcome.success else "failed"
        log_text = outcome.rendered if outcome.rendered is not None else ""
        done_step = _make_step(
            step_id,
            f"Tool: {intent.name}" + ("" if outcome.success else " (failed)"),
            done_status, "action",
            path=_tool_path(dict(intent.params or {})),
            log=log_text,
        )
        self._recorder.record(ctx, done_step)
        yield StepEvent(step=done_step)
        yield ToolResultEvent(outcome=outcome)
        ctx.messages.append(ChatMessage(role="tool", content=log_text, tool_call_id=intent.call_id))
        entry = self._executor.file_log_entry(intent, outcome)
        if entry:
            self._executor.persist_file_log(ctx.session_id, entry)
            yield FileLogEvent(entry=entry)
        item = self._executor.trash_item(intent, outcome)
        if item:
            yield TrashEvent(item=item)
        async for evt in self.run(ctx, is_resume=True):
            yield evt

    def _update_ledger(self, ctx: RunContext, intent, outcome) -> None:
        """把工具执行结果写入结构化工作记忆（异常安全，绝不打断主流程）。"""
        try:
            # P1-2：喂给成功率统计器（异常安全，不影响主流程）
            try:
                from tools.security.success_tracker import get_success_tracker
                get_success_tracker().record(
                    getattr(intent, "name", "") or "", bool(getattr(outcome, "success", False))
                )
            except Exception:
                logger.exception("[engine] success tracker record failed")

            ledger = ctx.ledger
            if not ledger.goal:
                ledger.goal = next(
                    (m.content for m in ctx.messages
                     if getattr(m, "role", "") == "user" and m.content
                     and not m.content.startswith("[Harness]")),
                    "",
                )[:300]
            ledger.record_attempt(intent.name, outcome.success, outcome.error or "")
            if outcome.success:
                arts = getattr(outcome, "artifacts", ()) or ()
                if arts:
                    for art in arts[:5]:
                        ledger.add_artifact(f"{intent.name}: {getattr(art, 'path', '') or str(art)[:120]}")
                else:
                    # 读类工具：把渲染摘要作为产物记一句，溢出时仍知道查到了什么
                    rendered = (outcome.rendered or "").strip()
                    if rendered:
                        ledger.add_artifact(f"{intent.name}: {rendered[:120]}")
            else:
                ledger.add_gap(f"{intent.name} 失败：{(outcome.error or '')[:120]}")
        except Exception:
            logger.exception("[engine] update ledger failed")

    # ────────── 私有步骤 ──────────

    async def _emit_user_step(self, ctx: RunContext) -> AsyncIterator[object]:
        if ctx.step_index != 0 or not ctx.messages:
            return
        last_user = next(
            (m.content for m in reversed(ctx.messages) if m.role == "user"), "",
        )
        if not last_user:
            return
        user_step = _make_step(
            f"{ctx.task_id}:{uuid.uuid4().hex[:8]}:user",
            last_user.strip(), "done", "user",
        )
        self._recorder.record(ctx, user_step)
        yield StepEvent(step=user_step)

    async def _emit_analysis_step(self, ctx: RunContext) -> AsyncIterator[object]:
        analysis_step = _make_step(
            f"{ctx.task_id}:{ctx.step_index + 1}:analysis",
            "Analyzing task...", "running", "think",
        )
        self._recorder.record(ctx, analysis_step)
        yield StepEvent(step=analysis_step)

    async def _decide(self, ctx: RunContext) -> Optional[dict]:
        try:
            return await self._decider.next(ctx)
        except Exception as exc:
            # 429 限流是可预期的外部状态，decider 已记录 warning，此处降级为
            # 结构化 error 事件返回给用户，不再重复打完整 traceback。
            from openai import RateLimitError
            if isinstance(exc, RateLimitError):
                logger.warning("[engine] decider rate-limited: %s", str(exc)[:200])
                return {
                    "kind": "error",
                    "stop_reason": "rate_limited",
                    "message": "模型服务繁忙（请求过于频繁），请稍后重试。",
                }
            logger.exception("[engine] decider.next failed")
            return {"kind": "error", "stop_reason": "llm_failed", "message": str(exc)}

    async def _handle_answer(self, ctx: RunContext, decision: dict) -> AsyncIterator[object]:
        last_outcome = getattr(ctx, "last_outcome", None)
        content = decision.get("content") or ""
        checker = self._verifier
        if hasattr(checker, "check_async"):
            passed, reason = await checker.check_async(ctx, last_outcome, answer=content)
        else:
            passed, reason = checker.check(ctx, last_outcome)
        try:
            ctx.ledger.set_verification(passed, reason)
        except Exception:
            pass
        if not passed:
            self._audit_rejects = getattr(self, "_audit_rejects", 0) + 1
            hint = reason
            # 反复拒绝时追加换工具提示，避免死循环
            if self._audit_rejects >= 2:
                hint += "；请换一种工具或方法，或如实说明无法完成。"
            ctx.messages.append(ChatMessage(role="user", content=f"[Harness] {hint}"))
            return
        self._audit_rejects = 0
        if content:
            ans_step = _make_step(
                f"{ctx.task_id}:{ctx.step_index}:answer",
                "Agent response", "done", "answer", log=content,
            )
            self._recorder.record(ctx, ans_step)
            yield StepEvent(step=ans_step)
            yield AnswerEvent(text=content)
        self._recorder.persist_status(ctx, TaskStatus.DONE.value)
        yield DoneEvent(task_status=TaskStatus.DONE.value, stop_reason="llm_stop")

    async def _handle_tool_calls(self, ctx: RunContext, decision: dict) -> AsyncIterator[object]:
        for tc in decision.get("tool_calls") or []:
            name = tc["name"]
            params = tc["params"]
            call_id = tc["call_id"]

            if self._decider.should_block_repeat(name, params):
                ctx.messages.append(ChatMessage(
                    role="tool", content="error: repeated identical call",
                    tool_call_id=call_id,
                ))
                yield ThinkingEvent(text="[harness] repeated call blocked")
                continue

            intent = ToolIntent(call_id=call_id, name=name, params=params)
            step_id = f"{ctx.task_id}:{ctx.step_index}:tool:{call_id}"
            start_step = _make_step(
                step_id, f"Tool: {name}", "running", "action",
                path=_tool_path(params),
            )
            self._recorder.record(ctx, start_step)
            yield StepEvent(step=start_step)
            yield ToolStartEvent(intent=intent)

            outcome = await self._executor.execute(intent, ctx)

            if outcome.status is ToolStatus.NEEDS_APPROVAL:
                approval = await self._executor.request_approval(intent, ctx, step_id=step_id)
                ctx.pending = PendingTool(
                    approval_id=approval["id"], intent=intent, step_id=step_id,
                )
                self._recorder.persist_snapshot(ctx)
                self._recorder.persist_status(ctx, TaskStatus.WAITING.value)
                waiting_step = _make_step(
                    step_id, f"Confirm tool: {name}", "waiting", "action",
                    path=_tool_path(params), approval=approval,
                )
                self._recorder.record(ctx, waiting_step)
                yield StepEvent(step=waiting_step)
                yield ApprovalRequiredEvent(approval_id=approval["id"], intent=intent)
                yield DoneEvent(task_status=TaskStatus.WAITING.value, stop_reason="approval_required")
                return

            ctx.last_outcome = outcome
            self._update_ledger(ctx, intent, outcome)
            done_status = "done" if outcome.success else "failed"
            log_text = outcome.rendered if outcome.rendered is not None else ""
            done_step = _make_step(
                step_id,
                f"Tool: {name}" + ("" if outcome.success else " (failed)"),
                done_status, "action",
                path=_tool_path(params),
                log=log_text,
            )
            self._recorder.record(ctx, done_step)
            yield StepEvent(step=done_step)
            yield ToolResultEvent(outcome=outcome)

            ctx.messages.append(ChatMessage(
                role="tool", content=log_text, tool_call_id=call_id,
            ))

            entry = self._executor.file_log_entry(intent, outcome)
            if entry:
                self._executor.persist_file_log(ctx.session_id, entry)
                yield FileLogEvent(entry=entry)
            item = self._executor.trash_item(intent, outcome)
            if item:
                yield TrashEvent(item=item)

            resources = self._executor.resources_from_outcome(outcome)
            if resources:
                res_step = _make_step(
                    f"{ctx.task_id}:{ctx.step_index}:resources:{call_id}",
                    f"Tool produced {len(resources)} resources",
                    "done", "resource", resources=resources,
                )
                self._recorder.record(ctx, res_step)
                yield StepEvent(step=res_step)