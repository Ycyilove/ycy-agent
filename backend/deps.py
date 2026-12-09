"""Global factories, now backed by core.runtime.Runtime."""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

from backend.config import (
    ALLOWED_CORS_ORIGINS,
    DEFAULT_MODEL,
    LOCAL_MODEL_CONFIG,
    MODEL_SOURCE,
    MODESCOPE_API_KEY,
    MODESCOPE_BASE_URL,
    SILICONFLOW_API_KEY,
    SILICONFLOW_BASE_URL,
)
import tools.loader
from mcp_client import MCPClientManager
from mcp_client.worker import MCPWorker, MCPManagerProxy
from core.task.service import AgentTaskService
from core.memory.session import get_session_memory
from core.llm.local_model import (
    get_local_model_service,
    download_model_from_modelscope,
    ModelSource,
)
from core.llm.provider import (
    ModelScopeLLM as LLMService,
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
    # 重构后的编排层不再使用旧 ToolShortlister；
    # 调优后的阈值已迁入 tools/discovery/semantics/index/strategies/shortlist.py。
    return None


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
        from core.task.verifier import ArtifactVerifier
        from core.tools.execution import (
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
            return to_openai_tools(get_registry(), allowed_danger_levels=allowed)

        decider = Decider(get_llm(), tools_schema_provider=_tools_schema)
        from core.memory import mem0_layer as _mem0
        executor = Executor(
            gateway, session_provider=get_session_memory,
            approvals=approvals, memory_writer=_mem0,
        )
        recorder = StepRecorder(get_session_memory)
        verifier = ArtifactVerifier()

        _task_engine = TaskEngine(
            decider=decider, executor=executor,
            recorder=recorder, verifier=verifier, max_steps=15,
        )
        return _task_engine


def get_approvals():
    global _approvals
    if _approvals is None:
        from core.tools.execution import SqliteApprovalCoordinator
        _approvals = SqliteApprovalCoordinator()
    return _approvals