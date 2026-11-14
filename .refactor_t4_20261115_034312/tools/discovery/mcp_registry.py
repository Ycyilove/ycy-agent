"""Dynamic MCP tool registration: extracted from ToolAgent.

Standalone functions bound to a registry + mcp manager via partial.
Signature of register_dynamic_tool mirrors the old ToolAgent method.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def register_dynamic_tool(
    *,
    name,
    description,
    parameters=None,
    handler=None,
    input_schema=None,
    origin="builtin",
    danger_level="safe",
    idempotent=False,
    essential_when=(),
    capability_tags=(),
    registry,
    mcp_manager=None,
):
    from tools.core.security.trust import assign_trust_level
    trust_level = assign_trust_level(name, origin, mcp_manager)
    logger.info(
        "[mcp_registry] register tool: %s (origin=%s, trust=L%d)",
        name, origin, trust_level,
    )
    registry.register_callable(
        handler,
        name=name,
        description=description,
        parameters=parameters,
        input_schema=input_schema,
        origin=origin,
        danger_level=danger_level,
        idempotent=idempotent,
        trust_level=trust_level,
        essential_when=tuple(essential_when or ()),
        capability_tags=tuple(capability_tags or ()),
    )
    return handler


def unregister_dynamic_tool(name, *, registry):
    metadata = registry.get_metadata(name)
    if metadata is None or metadata.origin != "mcp":
        return False
    return registry.unregister(name)


def make_register(registry, mcp_manager):
    def _register(**kwargs):
        return register_dynamic_tool(registry=registry, mcp_manager=mcp_manager, **kwargs)
    return _register


def make_unregister(registry):
    def _unregister(name):
        return unregister_dynamic_tool(name, registry=registry)
    return _unregister