"""全局工厂，现由 core.runtime.Runtime 支撑。"""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

import tools.loader
from mcp_client import MCPClientManager
from mcp_client.worker import MCPWorker, MCPManagerProxy
from core.task.service import AgentTaskService
from core.memory.session import get_session_memory
from core.llm.provider import (
    LLMProvider as LLMService,
    MultimodalClient as MultimodalService,
)
from core.runtime import Runtime, get_runtime, set_runtime
from rag import LocalRAGService

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_agent_task_service: Optional[AgentTaskService] = None
_task_engine = None
_approvals = None
_task_engine_lock = threading.Lock()


def get_tool_shortlister():
    """返回单例 ShortlistStrategy（新 engine 主链路工具召回用）。

    阈值调优（min_score=0.35 / STRONG_SCORE=0.55 / 动态 top_k / generic 保底）
    全部在策略内部；此处不再暴露 min_score 参数，避免调用方用 0.10 之类的
    噪声阈值覆盖掉调优值（这正是旧 ToolShortlister 半失效的根因）。
    """
    from tools.discovery.semantics.index.strategies.shortlist import (
        get_shortlist_strategy,
    )
    return get_shortlist_strategy()


def get_local_rag_service():
    r = get_runtime()
    if r is not None and r.rag is not None:
        return r.rag
    global _fallback_rag
    try:
        _fallback_rag
    except NameError:
        _fallback_rag = None
    if _fallback_rag is None:
        with _lock:
            if _fallback_rag is None:
                _fallback_rag = LocalRAGService()
    return _fallback_rag


def get_agent_task_service() -> AgentTaskService:
    global _agent_task_service
    if _agent_task_service is None:
        with _lock:
            if _agent_task_service is None:
                _agent_task_service = AgentTaskService(
                    agent_provider=None,
                    llm_provider=get_llm,
                    multimodal_provider=get_multimodal_client,
                    session_provider=get_session_memory,
                    rag_provider=get_local_rag_service,
                    orchestrator_provider=None,
                )
    return _agent_task_service


def get_llm():
    r = get_runtime()
    if r is not None and r.llm is not None:
        return r.llm
    global _fallback_llm
    try:
        _fallback_llm
    except NameError:
        _fallback_llm = None
    if _fallback_llm is None:
        with _lock:
            if _fallback_llm is None:
                _fallback_llm = LLMService()
    return _fallback_llm


def get_multimodal_client():
    r = get_runtime()
    if r is not None and r.multimodal is not None:
        return r.multimodal
    global _fallback_mm
    try:
        _fallback_mm
    except NameError:
        _fallback_mm = None
    if _fallback_mm is None:
        with _lock:
            if _fallback_mm is None:
                _fallback_mm = MultimodalService()
    return _fallback_mm


def get_task_engine():
    global _task_engine
    if _task_engine is not None:
        return _task_engine
    with _task_engine_lock:
        if _task_engine is not None:
            return _task_engine
        from core.task.engine import TaskEngine
        from core.task.decider import Decider
        from core.task.executor import Executor
        from core.task.recorder import StepRecorder
        from core.task.verifier import ArtifactVerifier, LLMCompletionVerifier
        from core.execution import (
            ExecutionGateway, DefaultPolicyEvaluator,
            SqliteApprovalCoordinator, RegistryToolInvoker,
        )
        from tools import get_registry, to_openai_tools

        global _approvals
        if _approvals is None:
            _approvals = SqliteApprovalCoordinator()
        approvals = _approvals

        def _url_checker(url):
            try:
                from tools.builtin.net.fetch import _check_url_safety
                return _check_url_safety(url)
            except Exception:
                return None

        policy = DefaultPolicyEvaluator(
            registry_provider=get_registry,
            url_checker=_url_checker,
            always_grant=approvals.is_always_allowed,
        )
        invoker = RegistryToolInvoker(
            registry_provider=get_registry,
            mcp_manager_provider=lambda: (get_runtime().mcp_proxy if get_runtime() else None),
        )
        gateway = ExecutionGateway(policy=policy, approvals=approvals, invoker=invoker)

        def _tools_schema(ctx):
            allowed = {"safe"} if ctx.mode == "ask" else {"safe", "medium", "high"}
            registry = get_registry()

            # ── 工具召回：按当前 goal 收敛工具目录 ──
            # 从最后一条 user 消息取 goal；召回失败/无结果时回退全量（安全降级）。
            goal = ""
            for m in reversed(ctx.messages):
                content = (getattr(m, "content", "") or "").strip()
                if getattr(m, "role", "") != "user" or not content:
                    continue
                # 跳过 verifier/engine 注入的 harness 反馈，取真实用户诉求
                if content.startswith("[Harness]"):
                    continue
                goal = content
                break
            names = None
            score_hints = None
            if goal:
                from tools.discovery.semantics.index.strategies.shortlist import (
                    select_tool_names,
                )

                # P1-1：健康状态检查器——剔除已下线/报错的动态 MCP 工具。
                def _tool_healthy(name: str, meta: Any) -> bool:
                    runtime = get_runtime()
                    proxy = runtime.mcp_proxy if runtime else None
                    if proxy is None or not name.startswith("mcp__"):
                        return True
                    parts = name.split("__", 2)
                    if len(parts) < 2:
                        return True
                    server = parts[1]
                    for st in (proxy.status() or []):
                        if st.get("name") == server:
                            return st.get("status") in (
                                "connected", "configured",
                            )
                    return False  # 找不到 server 状态 → 视为不健康

                try:
                    # P0-1：取回召回信号（相关度/歧义/generic），透传给 LLM
                    result = select_tool_names(
                        goal, registry,
                        failures=getattr(ctx, "failures", None),
                        mode=ctx.mode,
                        # 元工具始终保留：回答阶段补读大结果需要它
                        always_keep=("read_tool_result",),
                        strategy=get_tool_shortlister(),
                        return_signals=True,
                        # P0-2：源头过滤——候选池不含越权工具
                        allowed_danger_levels=allowed,
                        # P1-1：健康状态过滤
                        health_checker=_tool_healthy,
                    )
                    if isinstance(result, tuple):
                        names, score_hints = result
                    else:
                        names = result
                except Exception:
                    logger.exception("[deps] tool recall failed; using full catalog")

            return to_openai_tools(
                registry, allowed_danger_levels=allowed, shortlist=names,
                score_hints=score_hints,
            )

        decider = Decider(get_llm(), tools_schema_provider=_tools_schema)
        from core.memory import mem0_layer as _mem0
        executor = Executor(
            gateway, session_provider=get_session_memory,
            approvals=approvals, memory_writer=_mem0,
        )
        recorder = StepRecorder(get_session_memory)
        # LLM 主判定（语义层完成度审计）+ ArtifactVerifier 确定性兜底
        verifier = LLMCompletionVerifier(
            llm_provider=get_llm,
            deterministic=ArtifactVerifier(),
        )

        _task_engine = TaskEngine(
            decider=decider, executor=executor,
            recorder=recorder, verifier=verifier, max_steps=15,
        )
        return _task_engine


def get_approvals():
    global _approvals
    if _approvals is None:
        from core.execution import SqliteApprovalCoordinator
        _approvals = SqliteApprovalCoordinator()
    return _approvals