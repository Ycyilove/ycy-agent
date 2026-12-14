"""动态 MCP 工具注册：从 ToolAgent 中抽取。

独立函数，通过 partial 绑定到 registry 与 mcp manager。
register_dynamic_tool 的签名与旧 ToolAgent 方法保持一致。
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
    ready=True,
):
    from tools.security import assign_trust_level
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
        ready=bool(ready),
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

    # P2-2：附加就绪标记入口，供 MCP 连接事务完成后把工具置为 ready。
    # manager 用 duck-type 检查（hasattr(register_tool, "mark_ready")），
    # 不改注册函数签名，向后兼容其它注入源。
    _register.mark_ready = lambda names: [
        registry.set_ready(n, True) for n in (names or ())
    ]
    return _register


def make_unregister(registry):
    def _unregister(name):
        return unregister_dynamic_tool(name, registry=registry)
    return _unregister