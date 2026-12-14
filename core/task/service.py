"""Task orchestration for the Agent workbench.

关键设计：
    - RAG 兜底已移除——让 orchestrator 通过 search_knowledge 工具自己决策
    - thinking/answer 流解析抽到 stream_parser
    - prompt 构造抽到 prompts
    - 保留了 SSE 心跳、审批流、持久化等机制
"""

from __future__ import annotations

import asyncio
import inspect
import base64
import json
import logging
import mimetypes
import os
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, TYPE_CHECKING



from core.llm.prompts import attachment_label


logger = logging.getLogger(__name__)


def sse_event(event_type: str, **payload: Any) -> str:
    """Encode one JSON event for the browser's EventSource parser."""
    return (
        f"data: {json.dumps({'type': event_type, **payload}, ensure_ascii=False)}\n\n"
    )


async def with_sse_done(
    events: AsyncIterator[str],
    is_disconnected: Optional[Callable[[], Any]] = None,
) -> AsyncIterator[str]:
    """Append the conventional SSE terminator, with periodic heartbeat.

    is_disconnected: 可选，返回 bool 或 awaitable[bool] 的回调。
                     客户端断开时停止泵出事件并取消上游生成器。
    """
    HEARTBEAT_INTERVAL = 15.0

    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    _DONE = object()
    disconnected = False

    async def _check_disconnected() -> bool:
        if is_disconnected is None:
            return False
        try:
            result = is_disconnected()
            if inspect.isawaitable(result):
                result = await result
            return bool(result)
        except Exception:
            return False

    async def pump():
        nonlocal disconnected
        try:
            async for event in events:
                if await _check_disconnected():
                    disconnected = True
                    logger.info("[dsh][sse] client disconnected, stop pumping")
                    break
                await queue.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[dsh][sse] upstream generator raised")
            try:
                await queue.put(sse_event(
                    "error",
                    message=f"任务异常：{type(exc).__name__}: {exc}",
                ))
            except Exception:
                pass
        finally:
            try:
                await queue.put(_DONE)
            except Exception:
                pass

    pump_task = asyncio.create_task(pump())

    try:
        while True:
            try:
                item = await asyncio.wait_for(
                    queue.get(), timeout=HEARTBEAT_INTERVAL
                )
            except asyncio.TimeoutError:
                if await _check_disconnected():
                    logger.info("[dsh][sse] client disconnected at heartbeat")
                    disconnected = True
                    break
                yield ": keep-alive\n\n"
                continue
            if item is _DONE:
                break
            yield item
    finally:
        if not pump_task.done():
            pump_task.cancel()
            try:
                await pump_task
            except (asyncio.CancelledError, Exception):
                pass

    if disconnected:
        logger.info("[dsh][sse] stream ended due to client disconnect")
        return
    yield "data: [DONE]\n\n"

class AgentTaskService:
    """Coordinate task planning, tool execution, approvals, and persistence."""

    def __init__(
        self,
        agent_provider: Callable[[], Any],
        llm_provider: Callable[[], Any],
        multimodal_provider: Callable[[], Any],
        session_provider: Callable[[], Any],
        rag_provider: Optional[Callable[[], Any]] = None,
        orchestrator_provider: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._agent_provider = agent_provider
        self._llm_provider = llm_provider
        self._multimodal_provider = multimodal_provider
        self._session_provider = session_provider
        self._rag_provider = rag_provider
        self._orchestrator_provider = orchestrator_provider

    # ────────── 待审批管理 ──────────

    def _persist_task(
        self,
        task_id: str,
        session_id: str,
        message: str,
        mode: str,
        workspace: Optional[List[str]],
        attachments: List[Dict[str, Any]],
    ) -> None:
        memory = self._session_provider()
        title = (message or "").strip().replace("\n", " ")[:40]
        if not title and attachments:
            title = f"处理 {len(attachments)} 个附件"
        if not title:
            title = "新任务"
        if not hasattr(memory, "create_task"):
            return
        memory.create_task({
            "task_id": task_id,
            "session_id": session_id,
            "title": title,
            "status": "running",
            "mode": mode,
            "workspace": workspace or [],
            "attachments": [
                {"name": attachment_label(a), "type": a.get("content_type")}
                for a in (attachments or [])
            ],
        })

    def _persist_step(self, task_id: str, step: Dict[str, Any]) -> None:
        memory = self._session_provider()
        if not hasattr(memory, "upsert_step"):
            return
        try:
            memory.upsert_step(task_id, step)
        except Exception:
            logger.exception("持久化步骤失败: %s", step.get("id"))

    def _persist_task_status(self, task_id: str, status: str) -> None:
        memory = self._session_provider()
        if not hasattr(memory, "update_task"):
            return
        try:
            memory.update_task(task_id, status=status)
        except Exception:
            logger.exception("持久化任务状态失败: %s", task_id)

    def _persist_file_log(self, session_id: str, entry: Dict[str, Any]) -> None:
        """持久化文件操作日志。read 操作不落盘。"""
        if not session_id or not entry:
            return
        action = entry.get("action")
        if action == "read":
            return   # 读操作太频繁，不持久化
        memory = self._session_provider()
        if not hasattr(memory, "add_file_log"):
            return
        try:
            memory.add_file_log(session_id, entry)
        except Exception:
            logger.exception("持久化 file_log 失败: %s", entry.get("id"))

    def _emit_file_log(
        self, session_id: str, entry: Dict[str, Any]
    ) -> str:
        """持久化 + 发 SSE。"""
        self._persist_file_log(session_id, entry)
        return sse_event("file_log", entry=entry)

    def _emit_step(self, task_id: str, step: Dict[str, Any]) -> str:
        self._persist_step(task_id, step)
        return sse_event("step", step=step)

    # ────────── 会话 ──────────

    def _ensure_session(self, session_id: Optional[str], message: str) -> str:
        memory = self._session_provider()
        name = message.strip().replace("\n", " ")[:40] or "Agent 任务"
        if session_id:
            return memory.ensure_session(session_id, name)
        return memory.create_session(name)

    # ────────── Step 构造 ──────────

    @staticmethod
    def _step(
        step_id: str,
        label: str,
        status: str,
        kind: str = "think",
        **extra: Any,
    ) -> Dict[str, Any]:
        return {
            "id": step_id,
            "label": label,
            "status": status,
            "kind": kind,
            **extra,
        }

    # ────────── 工作区 ──────────

    @staticmethod
    def _normalise_workspace(workspace: Optional[List[str]]) -> List[str]:
        return [
            os.path.abspath(path)
            for path in (workspace or [])
            if str(path).strip()
        ]

    # ────────── 附件 ──────────

    @staticmethod
    def _attachment_label(attachment: Dict[str, Any]) -> str:
        return attachment_label(attachment)

    def _build_multimodal_messages(
        self,
        message: str,
        attachments: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        content: List[Dict[str, Any]] = []
        for attachment in attachments:
            filename = attachment_label(attachment)
            content_type = (
                attachment.get("content_type")
                or mimetypes.guess_type(filename)[0]
            )
            content_type = content_type or "application/octet-stream"
            source_type = "file" if content_type == "application/pdf" else "image"
            content.append({
                "type": source_type,
                "source": {
                    "type": "base64",
                    "media_type": content_type,
                    "data": base64.b64encode(
                        attachment.get("content") or b""
                    ).decode("ascii"),
                },
            })
        content.append({"type": "text", "text": message or "请分析这些附件。"})
        return [{"role": "user", "content": content}]

    def _build_multimodal_message(
        self,
        message: str,
        attachments: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        return self._build_multimodal_messages(message, attachments)[0]["content"]

    @staticmethod
    def _is_multimodal(attachment: Dict[str, Any]) -> bool:
        filename = attachment_label(attachment)
        content_type = (attachment.get("content_type") or "").lower()
        suffix = Path(filename).suffix.lower()
        return content_type.startswith("image/") or suffix == ".pdf"

    # ────────── 会话输入记录 ──────────

    def _record_session_input(
        self,
        session_id: str,
        message: str,
        attachments: List[Dict[str, Any]],
    ) -> None:
        memory = self._session_provider()
        file_ids = []
        for attachment in attachments:
            file_ids.append(
                memory.add_session_file(
                    session_id,
                    attachment_label(attachment),
                    file_type=attachment.get("content_type"),
                )
            )
        memory.add_message(
            session_id,
            "user",
            message or "请处理附件。",
            file_ids=file_ids,
        )

    # ────────── 工具辅助 ──────────

    def _collect_session_resources(self, session_id: str) -> List[Dict[str, Any]]:
        if not session_id:
            return []
        try:
            memory = self._session_provider()
            files = memory.get_session_files(session_id)
        except Exception:
            return []

        resources: List[Dict[str, Any]] = []
        for f in files:
            file_id = f.get("file_id")
            file_name = (f.get("file_name") or "").lower()
            file_type = (f.get("file_type") or "").lower()
            is_image = file_type.startswith("image/") or file_name.endswith(
                (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
            )
            if not is_image:
                continue
            resources.append({
                "id": f"session-{file_id}",
                "kind": "image",
                "filename": f.get("file_name") or "attachment",
                "url": f"/api/session/file/{file_id}/content",
                "source": "session",
            })
        return resources

    # ────────── 流式回答 ──────────

    async def _stream_answer(
        self,
        task_id: str,
        session_id: str,
        prior_messages: List[Dict[str, str]],
        message: str,
        mode: str,
        attachments: List[Dict[str, Any]],
        turn_id: str,
        rag_context: Optional[str] = None,
        rag_resources: Optional[List[Dict[str, Any]]] = None,
        tool_context: Optional[List[str]] = None,
    ) -> AsyncIterator[str]:
        """串联 answer_stream 的 7 个模块。

        具体逻辑在 core/task/answer/ 下：
            multimodal.py / prompt_build.py / provider_call.py
            splitter_bridge.py / fallback_search.py
            asset_resolve.py / orchestrator.py
        """
        from core.task.answer import answer_stream

        async for evt in answer_stream(
            task_id=task_id,
            session_id=session_id,
            prior_messages=prior_messages,
            message=message,
            mode=mode,
            attachments=attachments,
            turn_id=turn_id,
            rag_context=rag_context,
            rag_resources=rag_resources,
            tool_context=tool_context,
            make_step=self._step,
            emit_step=self._emit_step,
            session_provider=self._session_provider,
            rag_provider=self._rag_provider,
            llm_provider=self._llm_provider,
            multimodal_provider=self._multimodal_provider,
            agent_provider=self._agent_provider,
            persist_task_status=self._persist_task_status,
        ):
            yield evt



    # ────────── orchestrator 事件 → SSE ──────────

    async def stream_task(
        self,
        *,
        task_id: Optional[str],
        message: str,
        history: List[Dict[str, str]],
        mode: str,
        workspace: Optional[List[str]],
        session_id: Optional[str],
        auto_discover_mcp: bool = False,
        attachments: List[Dict[str, Any]],
    ) -> AsyncIterator[str]:
        async for evt in self._stream_task_via_engine(
            task_id=task_id, message=message, history=history, mode=mode,
            workspace=workspace, session_id=session_id,
            auto_discover_mcp=auto_discover_mcp, attachments=attachments,
        ):
            yield evt


    async def stream_approval(
        self,
        task_id: str,
        approval_id: str,
        action: str,
    ) -> AsyncIterator[str]:
        async for evt in self.stream_approval_via_engine(task_id, approval_id, action):
            yield evt


    async def _stream_task_via_engine(
        self, *, task_id, message, history, mode, workspace,
        session_id, auto_discover_mcp, attachments,
    ):
        from core.contracts import RunContext, Budget, ChatMessage, ToolCall
        from backend.deps import get_task_engine
        from infra.debug_log.llm import begin_turn, end_turn
        from infra.debug_log.mem0 import begin_task as begin_mem0_task, end_task as end_mem0_task

        # 1. 等待依赖就绪
        try:
            from core.memory.mem0_layer import wait_until_ready
            await wait_until_ready(timeout=5)
        except Exception:
            logger.exception("wait_until_ready failed")

        engine = get_task_engine()
        
        # 2. 开启 Turn (增加幂等性检查)
        current_ctx = None
        try:
            # 检查是否已有活跃 Turn，避免嵌套
            from infra.debug_log.llm import current_turn
            if current_turn() is None:
                current_ctx = begin_turn(session_id=session_id, task_id=task_id, question=message)
            else:
                logger.warning("[service] Turn already active, skipping begin_turn")
        except Exception:
            logger.exception("begin_turn failed")

        try:
            begin_mem0_task(session_id=session_id, task_id=task_id, question=message)
        except Exception:
            logger.exception("begin_mem0_task failed")

        # 3. 初始化会话和任务
        session_id = self._ensure_session(session_id, message)
        task_id = task_id or f"task-{uuid.uuid4().hex}"

        self._persist_task(
            task_id=task_id, session_id=session_id, message=message,
            mode=mode, workspace=workspace, attachments=attachments,
        )
        self._record_session_input(session_id, message, attachments)

        # 4. 构造消息历史
        memory = self._session_provider()
        prior = memory.get_conversation_context(session_id, 30) if session_id else history
        from core.task.answer.prompt_build import trim_history
        prior = trim_history(prior, max_user_chars=600, max_assistant_chars=300)

        from datetime import date
        current_date = date.today().isoformat()
        messages = [ChatMessage(
            role="system",
            content=(
                "You are an agent. Use tools to accomplish the user's goal. "
                "Never fabricate results.\n"
                f"Current date (system truth, not training knowledge): {current_date}. "
                "Use it for 'today'/'latest'/'recent' queries and search parameters."
            ),
        )]
        for m in prior:
            role = m.get("role")
            if role not in ("user", "assistant", "tool"):
                continue
            tcs = tuple(
                ToolCall(
                    id=tc.get("id", ""),
                    name=(tc.get("function") or {}).get("name", ""),
                    arguments=(tc.get("function") or {}).get("arguments", "{}"),
                )
                for tc in (m.get("tool_calls") or [])
            )
            messages.append(ChatMessage(
                role=role,
                content=m.get("content") or "",
                tool_calls=tcs,
                tool_call_id=m.get("tool_call_id"),
            ))
        if message.strip():
            _last_is_current = (
                prior
                and prior[-1].get("role") == "user"
                and (prior[-1].get("content") or "").strip() == message.strip()
            )
            if not _last_is_current:
                messages.append(ChatMessage(role="user", content=message))

        ctx = RunContext(
            task_id=task_id,
            session_id=session_id,
            mode=mode,
            messages=messages,
            workspace=tuple(self._normalise_workspace(workspace) or ()),
            budget=Budget(max_steps=15),
        )

        from tools.builtin import meta as _tr
        _tr.set_task_context(task_id)

        try:
            async for evt in engine.run(ctx):
                d = evt.to_sse_dict()
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\n\n"
        except Exception as e:
            logger.exception(f"[service] Engine run failed for task {task_id}")
            error_payload = {
                "type": "error",
                "message": f"任务执行出错: {str(e)}",
                "code": "engine_crashed"
            }
            yield "data: " + json.dumps(error_payload, ensure_ascii=False) + "\n\n"
        finally:
            _tr.set_task_context("")
            # 调用 end_turn (现在它是幂等的，调用两次也没事)
            try:
                from infra.debug_log.llm import end_turn
                end_turn()
            except Exception:
                logger.exception("[service] end_turn failed")
            
            try:
                from infra.debug_log.mem0 import end_task as end_mem0_task
                end_mem0_task()
            except Exception:
                pass

    async def stream_approval_via_engine(self, task_id, approval_id, action):
        from core.contracts import RunContext
        from backend.deps import get_task_engine, get_approvals

        from core.memory.mem0_layer import wait_until_ready
        try:
            await wait_until_ready(timeout=5)
        except Exception:
            logger.exception("wait_until_ready failed")
        
        engine = get_task_engine()
        approvals = get_approvals()
        memory = self._session_provider()
        task = memory.get_task(task_id) if hasattr(memory, "get_task") else None
        if not task:
            yield "data: " + json.dumps({"type": "error", "message": "task not found"}, ensure_ascii=False) + "\n\n"
            return
        session_id = task.get("session_id")

        if action not in {"allow", "allow-always"}:
            await approvals.decide(approval_id, session_id, "deny")
            step = self._step(f"{task_id}:approval:denied", "Approval denied", "failed", "action")
            self._persist_step(task_id, step)
            self._persist_task_status(task_id, "failed")
            yield "data: " + json.dumps({"type": "step", "step": step}, ensure_ascii=False) + "\n\n"
            yield "data: " + json.dumps({"type": "done", "task_status": "failed"}, ensure_ascii=False) + "\n\n"
            return

        ok = await approvals.decide(approval_id, session_id, action)
        if not ok:
            yield "data: " + json.dumps({"type": "error", "message": "approval stale"}, ensure_ascii=False) + "\n\n"
            return

        snapshot = memory.get_task_snapshot(task_id)
        if not snapshot:
            yield "data: " + json.dumps({"type": "error", "message": "no snapshot for task"}, ensure_ascii=False) + "\n\n"
            return

        ctx = RunContext.from_snapshot(snapshot)
        grant = await approvals.consume(approval_id, ctx)
        if grant is None:
            yield "data: " + json.dumps({"type": "error", "message": "grant mismatch"}, ensure_ascii=False) + "\n\n"
            return

        from tools.builtin import meta as _tr
        _tr.set_task_context(task_id)
        
        # ✅ 关键修复：跟踪是否已经发送过 answer 事件
        has_sent_answer = False
        
        try:
            async for evt in engine.resume(ctx, grant):
                d = evt.to_sse_dict()
                # 检查是否是 answer 事件
                if d.get("type") == "answer":
                    has_sent_answer = True
                yield "data: " + json.dumps(d, ensure_ascii=False, default=str) + "\n\n"
                
            # ✅ 兜底：如果引擎运行结束但没发 answer，尝试从内存中找最后一条助手回复
            # 这通常发生在审计失败或直接结束的情况下
            if not has_sent_answer:
                last_assistant_msg = next(
                    (m.content for m in reversed(ctx.messages) if m.role == "assistant" and m.content),
                    None
                )
                if last_assistant_msg:
                    ans_step = self._step(
                        f"{task_id}:approval-final-answer",
                        "Agent 回复",
                        "done",
                        "answer",
                        log=last_assistant_msg
                    )
                    self._persist_step(task_id, ans_step)
                    yield "data: " + json.dumps({"type": "step", "step": ans_step}, ensure_ascii=False) + "\n\n"
                    yield "data: " + json.dumps({"type": "answer", "text": last_assistant_msg}, ensure_ascii=False) + "\n\n"
                    
        finally:
            _tr.set_task_context("")