"""tools 包入口：仅 re-export。实现见 tools/registry.py。"""
from .registry import (
    tool, get_registry, registry,
    ToolRegistry, ToolMetadata, to_openai_tools,
)
__all__ = ["tool","get_registry","registry","ToolRegistry","ToolMetadata","to_openai_tools"]
