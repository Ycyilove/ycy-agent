"""用户偏好记忆工具（跨会话）。

让 Agent 能显式记住/遗忘用户偏好，例如：
    "以后都用中文回答" → remember_preference
    "我习惯用 VS Code" → remember_preference
    回答时自动召回（由 prompt_build.inject_memory_intent 注入）。
"""

from __future__ import annotations

from typing import Any, Dict, List

from tools import tool


@tool(
    name="remember_preference",
    description=(
        "记住一条用户偏好/约束，跨会话长期有效。"
        "用于'以后都用中文回答''不要生成 PDF''我习惯用 VS Code'等稳定偏好。"
        "偏好会在后续对话中自动影响回答方式。"
    ),
    parameters={
        "preference": {"type": "str", "description": "要记住的偏好内容（自然语言）"},
    },
    required=["preference"],
    examples=[
        "remember_preference(preference='以后都用中文回答')",
        "remember_preference(preference='生成的文档默认放在 D:/output')",
    ],
    category="memory",
    danger_level="safe",
    essential_when=("memory", "remember"),
    capability_tags=("memory", "preference", "remember", "记忆", "偏好"),
)
def remember_preference(preference: str, session_id: str = "") -> Dict[str, Any]:
    """记住一条用户偏好。"""
    try:
        from core.memory.mem0_layer import (
            remember_preference as _remember,
            get_user_id,
            _enabled,
        )
        if not _enabled:
            return {
                "success": False,
                "error": "记忆功能未启用（MEM0_ENABLED=0 或 mem0 未安装）",
            }
        text = str(preference or "").strip()
        if not text:
            return {"success": False, "error": "偏好内容不能为空"}
        # 从当前 task 上下文自动取 session_id（模型不会传这个内部参数）。
        # 旧实现引用不存在的 tools.security.gateway.get_security_context，
        # 恒走 except 导致 sid 永远为空；改用 mem0 调试层的 contextvar 上下文。
        sid = session_id
        if not sid:
            try:
                from infra.debug_log.mem0 import current_task
                ctx = current_task()
                sid = ctx.session_id if ctx else ""
            except Exception:
                sid = ""
        ok = _remember(sid, text)
        return {
            "success": bool(ok),
            "preference": text,
            "scope": "cross-session",
            "user_id": get_user_id(),
        }
    except Exception as exc:
        return {"success": False, "error": f"记忆失败: {type(exc).__name__}: {exc}"}


@tool(
    name="recall_preferences",
    description=(
        "查看当前记住的所有用户偏好（跨会话）。"
        "用于'你记得我有什么偏好吗''列出我的设置'等。"
    ),
    parameters={},
    required=[],
    examples=["recall_preferences()"],
    category="memory",
    danger_level="safe",
    essential_when=("memory", "recall"),
    capability_tags=("memory", "preference", "recall", "记忆", "偏好"),
)
def recall_preferences_tool() -> Dict[str, Any]:
    """召回所有用户偏好。"""
    try:
        from core.memory.mem0_layer import recall_preferences as _recall, _enabled
        if not _enabled:
            return {"success": False, "error": "记忆功能未启用"}
        prefs = _recall(limit=20) or []
        return {
            "success": True,
            "count": len(prefs),
            "preferences": prefs,
        }
    except Exception as exc:
        return {"success": False, "error": f"召回失败: {type(exc).__name__}: {exc}"}


@tool(
    name="clear_preferences",
    description=(
        "清空所有已记住的用户偏好（用户主动要求遗忘时）。"
        "⚠️ 此操作不可逆，会删除该用户的所有记忆事实。"
    ),
    parameters={},
    required=[],
    examples=["clear_preferences()"],
    category="memory",
    danger_level="medium",
    essential_when=("memory", "forget", "clear"),
    capability_tags=("memory", "forget", "clear", "遗忘", "清除"),
)
def clear_preferences_tool() -> Dict[str, Any]:
    """清空用户偏好。"""
    try:
        from core.memory.mem0_layer import clear_preferences as _clear, _enabled
        if not _enabled:
            return {"success": False, "error": "记忆功能未启用"}
        removed = _clear()
        return {"success": True, "removed": removed}
    except Exception as exc:
        return {"success": False, "error": f"清空失败: {type(exc).__name__}: {exc}"}


__all__ = ["remember_preference", "recall_preferences_tool", "clear_preferences_tool"]
