"""Boot / shutdown. Now returns a Runtime instance."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)


async def boot_all(
    *,
    get_llm: Callable[[], Any],
    get_local_rag_service: Callable[[], Any],
    get_tool_shortlister: Callable[[], Any],
    mcp_client_manager: Any,
):
    from core.runtime import Runtime, set_runtime
    from infra.observability import init_langfuse
    from core.memory.mem0_layer import init_mem0

    runtime = Runtime()
    runtime.mcp_proxy = mcp_client_manager

    try:
        init_langfuse()
    except Exception:
        logger.exception("Langfuse init failed")

    # Wire ports FIRST: get_llm() and get_local_rag_service() need ConfigPort.
    try:
        from bootstrap.ports import wire_ports
        from core.memory import mem0_layer
        from tools.discovery.mcp_discovery import make_search_port
        from core.tools.execution.approval_coordinator import SqliteApprovalCoordinator
        runtime.approvals = SqliteApprovalCoordinator()
        from tools import get_registry
        wire_ports(
            memory_layer=mem0_layer,
            search_adapter=make_search_port(),
            rag_service_provider=get_local_rag_service,
            registry_provider=get_registry,
        )
    except Exception:
        logger.exception("[boot] wire_ports failed")

    runtime.llm = get_llm()
    runtime.rag = get_local_rag_service()

    async def _warmup_then_mem0():
        try:
            vs = runtime.rag.vector_store if runtime.rag else None
            if vs is not None:
                await asyncio.to_thread(lambda: vs._generate_embeddings(["warmup"]))
                logger.info("[boot] RAG embedding warmed up")
        except Exception:
            logger.exception("[boot] RAG warmup failed")
        if os.getenv("MEM0_ENABLED", "1") != "0":
            try:
                await asyncio.to_thread(init_mem0)
                logger.info("[boot] mem0 initialized")
            except Exception:
                logger.exception("[boot] mem0 init failed")

    runtime.track(asyncio.create_task(_warmup_then_mem0()))

    try:
        from core.resource.store import cleanup_expired
        await asyncio.to_thread(cleanup_expired)
    except Exception:
        logger.exception("cleanup_expired failed")

    try:
        from tools.discovery import mcp_discovery
        from tools import get_registry
        from tools.discovery.mcp_registry import make_register, make_unregister
        registry = get_registry()
        mcp_discovery.set_mcp_discovery_context(
            manager_provider=lambda: mcp_client_manager,
            register_tool=make_register(registry, mcp_client_manager),
            unregister_tool=make_unregister(registry),
            llm_provider=get_llm,
        )
    except Exception:
        logger.exception("MCP discovery context inject failed")

    async def _build_mcp_index():
        try:
            from tools.discovery.mcp_intent_index import load_or_build_index
            await asyncio.to_thread(load_or_build_index, mcp_client_manager)
            logger.info("[boot] MCP intent index ready")
        except Exception:
            logger.exception("[boot] MCP index build failed")

    runtime.track(asyncio.create_task(_build_mcp_index()))

    try:
        from infra.lazy_loader import preload_all_in_background
        preload_all_in_background()
    except Exception:
        logger.exception("[boot] preload failed")

    set_runtime(runtime)
    logger.info("[boot] boot_all complete")
    return runtime


async def shutdown_all(*, runtime) -> None:
    if runtime is not None:
        await runtime.shutdown()