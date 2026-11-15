"""Wire ports at startup. No dynamic __getattr__ forwarding."""
from __future__ import annotations
import logging
from dataclasses import dataclass
from typing import Any, Callable
from core import ports
logger = logging.getLogger(__name__)
class _RAGAdapter:
    def __init__(self, rag_provider):
        self._rag_provider = rag_provider
    def resolve_asset_tags(self, text, resources):
        return self._rag_provider().resource_manager.resolve_asset_tags(text, resources)
    def search(self, query, top_k, **kwargs):
        return self._rag_provider().search(query, top_k, **kwargs)
    def get_stats(self):
        return self._rag_provider().get_stats()
class _ToolAdapter:
    def __init__(self, registry_provider):
        self._registry_provider = registry_provider
    def list_tools(self, allowed_danger_levels=None):
        reg = self._registry_provider()
        out = {}
        for name, meta in reg.get_all_metadata().items():
            if allowed_danger_levels is not None and meta.danger_level not in allowed_danger_levels:
                continue
            out[name] = meta
        return out
    def get_metadata(self, name):
        return self._registry_provider().get_metadata(name)
    def format_result(self, result):
        from tools.core.format import format_outcome
        return format_outcome(result)
@dataclass(frozen=True)
class ConfigSnapshot:
    DEFAULT_MODEL: str
    LOCAL_MODEL_CONFIG: Any
    MODESCOPE_API_KEY: str
    MODESCOPE_BASE_URL: str
    SILICONFLOW_API_KEY: str
    SILICONFLOW_BASE_URL: str
    BAILIAN_API_KEY: str
    BAILIAN_BASE_URL: str
    YUNDU_API_KEY: str
    YUNDU_BASE_URL: str
    MODEL_SOURCE: Any
    RAG_EMBEDDING_MODEL: str
    LANGFUSE_ENABLED: bool
    LANGFUSE_PUBLIC_KEY: str
    LANGFUSE_SECRET_KEY: str
    LANGFUSE_HOST: str
    SANDBOX_BACKEND: str
    E2B_API_KEY: str
    E2B_TEMPLATE: str
    @classmethod
    def from_backend_config(cls) -> "ConfigSnapshot":
        from backend import config as c
        return cls(
            DEFAULT_MODEL=c.DEFAULT_MODEL,
            LOCAL_MODEL_CONFIG=c.LOCAL_MODEL_CONFIG,
            MODESCOPE_API_KEY=c.MODESCOPE_API_KEY,
            MODESCOPE_BASE_URL=c.MODESCOPE_BASE_URL,
            SILICONFLOW_API_KEY=c.SILICONFLOW_API_KEY,
            SILICONFLOW_BASE_URL=c.SILICONFLOW_BASE_URL,
            BAILIAN_API_KEY=getattr(c, "BAILIAN_API_KEY", ""),
            BAILIAN_BASE_URL=getattr(c, "BAILIAN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
            YUNDU_API_KEY=getattr(c, "YUNDU_API_KEY", ""),
            YUNDU_BASE_URL=getattr(c, "YUNDU_BASE_URL", ""),
            MODEL_SOURCE=c.MODEL_SOURCE,
            RAG_EMBEDDING_MODEL=c.RAG_EMBEDDING_MODEL,
            LANGFUSE_ENABLED=c.LANGFUSE_ENABLED,
            LANGFUSE_PUBLIC_KEY=c.LANGFUSE_PUBLIC_KEY,
            LANGFUSE_SECRET_KEY=c.LANGFUSE_SECRET_KEY,
            LANGFUSE_HOST=c.LANGFUSE_HOST,
            SANDBOX_BACKEND=c.SANDBOX_BACKEND,
            E2B_API_KEY=c.E2B_API_KEY,
            E2B_TEMPLATE=c.E2B_TEMPLATE,
        )
def wire_ports(*, memory_layer, search_adapter, rag_service_provider,
               registry_provider):
    def _safe(name, fn):
        try:
            fn()
            logger.info("[bootstrap] port wired: %s", name)
        except Exception:
            logger.exception("[bootstrap] port wire failed: %s", name)
    _safe("memory_reader", lambda: ports.set_memory_reader(memory_layer))
    _safe("memory_writer", lambda: ports.set_memory_writer(memory_layer))
    _safe("search_port", lambda: ports.set_search_port(search_adapter))
    _safe("rag_port", lambda: ports.set_rag_port(_RAGAdapter(rag_service_provider)))
    _safe("tool_catalog", lambda: ports.set_tool_catalog(_ToolAdapter(registry_provider)))
    _safe("config", lambda: ports.set_config(ConfigSnapshot.from_backend_config()))