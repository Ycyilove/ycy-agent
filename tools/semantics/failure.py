"""Tool failure classification + recovery hints.

设计原则（dsh 风格）：
    **只在 LLM 从原文拿不到信息时补充 hint**，其余一律信任 LLM 读原文。
    本版在保留该原则的前提下，补齐两类原文拿不到的信息：
        1) 失败类别对应的「下一步策略」（不要盲重试 / 换工具 / 需审批 / 换关键词）
        2) 同一工具连续失败时的重试计数提醒（避免无限重试）

失败类型：
    TOOL_NOT_FOUND        工具名不存在 → 给相似工具
    PERMISSION_DENIED     安全网关/策略拒绝 → 提示换工具，不要重试
    APPROVAL_REQUIRED     需审批 → 提示审批机制
    TIMEOUT               超时 → 提示缩小范围
    RATE_LIMITED          限流 → 提示放慢/稍后重试
    CONNECTION_FAILED     连接失败 → 提示换 server
    DISCOVERY_NO_MATCH    探索无匹配 → 提示换关键词/能力描述
    INVALID_PARAMS        参数错误 → 原文通常已含，仅极简提示
    UNCLASSIFIED          其余 → 空 hint（信任原文）
"""

from __future__ import annotations

from typing import Dict, List, Optional

# 分类 → 下一步建议（只写 LLM 从错误原文拿不到的「策略」）
_STRATEGY_HINTS: Dict[str, str] = {
    "PERMISSION_DENIED": (
        "该工具被安全策略拒绝，重复相同调用不会成功。"
        "请改用其他工具完成目标，或向用户说明权限限制。"
    ),
    "APPROVAL_REQUIRED": (
        "该操作需要用户审批后才能执行。请等待界面弹出的确认卡片并作出选择；"
        "若未看到审批卡片，说明当前会话未发起审批流程，请停止重试并向用户说明需要授权。"
        "不要自行改写参数绕过审批。"
    ),
    "TIMEOUT": (
        "本次执行超时。可缩小处理范围、减少数据量后重试；"
        "若多次超时请改用更轻量的工具。"
    ),
    "RATE_LIMITED": (
        "触发限流。请降低调用频率或稍后再试，"
        "不要把同一请求连续重复发送。"
    ),
    "CONNECTION_FAILED": (
        "目标服务连接失败。可尝试重新发现/连接同类服务，"
        "或改用本地工具；直接重试同一地址通常无效。"
    ),
    "DISCOVERY_NO_MATCH": (
        "未发现匹配的服务。请换用更宽泛的英文能力关键词"
        "（从具体到 general），或用用户原话重试 discover。"
    ),
}

# 连续失败次数阈值：达到后强制提示换策略
_RETRY_WARN_THRESHOLD = 3


def classify_failure(error_message: str) -> str:
    """把错误原文归类。只分类能给出「原文之外策略」的情况。"""
    err = (error_message or "").lower()

    if any(kw in err for kw in (
        "tool not found", "unknown tool", "no such tool",
        "tool_not_found", "工具不存在", "工具未注册",
    )):
        return "TOOL_NOT_FOUND"

    # 安全网关拒绝（中文原文见 gateway.py: "安全网关拒绝: ..."）
    if any(kw in err for kw in (
        "安全网关拒绝", "不在允许列表", "不在允许范围",
        "security", "forbidden", "permission denied", "not allowed",
        "信任级别", "拒绝",
    )):
        return "PERMISSION_DENIED"

    if any(kw in err for kw in (
        "需要审批", "需审批", "approval", "缺少 __approval_id__",
        "审批校验失败", "needs_approval",
    )):
        return "APPROVAL_REQUIRED"

    if any(kw in err for kw in (
        "timeout", "timed out", "超时",
    )):
        return "TIMEOUT"

    if any(kw in err for kw in (
        "rate limit", "rate_limit", "too many requests", "限流", "429",
    )):
        return "RATE_LIMITED"

    if any(kw in err for kw in (
        "connection failed", "connection refused", "connect failed",
        "连接失败", "无法连接", "unreachable", "econnrefused",
    )):
        return "CONNECTION_FAILED"

    if any(kw in err for kw in (
        "no match", "no matching", "未发现匹配", "没有匹配",
        "no servers found", "no candidates", "无匹配服务",
    )):
        return "DISCOVERY_NO_MATCH"

    if any(kw in err for kw in (
        "参数名错误", "unexpected keyword", "missing required",
        "invalid parameter", "参数校验",
    )):
        return "INVALID_PARAMS"

    return "UNCLASSIFIED"


def _find_similar_tools(
    failed_tool: str,
    available_tools: Optional[List[str]],
) -> List[str]:
    """找同类工具：同 server 优先，再退到全局关键词匹配。"""
    if not available_tools:
        return []

    basename = failed_tool.rsplit("__", 1)[-1].lower()

    server_prefix = ""
    if failed_tool.startswith("mcp__"):
        parts = failed_tool.split("__", 2)
        if len(parts) == 3:
            server_prefix = f"mcp__{parts[1]}__"

    if any(k in basename for k in ("write", "edit", "create", "save")):
        kws = ("write", "edit", "create", "save")
    elif any(k in basename for k in ("read", "get", "cat", "open")):
        kws = ("read", "get", "cat", "open")
    elif any(k in basename for k in ("move", "rename")):
        kws = ("move", "rename")
    elif any(k in basename for k in ("search", "find", "grep", "query")):
        kws = ("search", "find", "grep", "query")
    elif any(k in basename for k in ("list", "dir", "tree")):
        kws = ("list", "dir", "tree")
    elif any(k in basename for k in ("delete", "remove")):
        kws = ("delete", "remove")
    else:
        if server_prefix:
            return [
                name for name in available_tools
                if name.startswith(server_prefix) and name != failed_tool
            ][:5]
        return []

    same_server = [
        name for name in available_tools
        if server_prefix
        and name.startswith(server_prefix)
        and name != failed_tool
        and any(kw in name.lower() for kw in kws)
    ]
    if same_server:
        return same_server[:5]

    # 同 server 无同功能工具 → 退回同 server 的任意其他工具。
    # 场景：工具名拼错（如 mcp__a__write_file 实际叫 mcp__a__save_file），
    # 此时列出同 server 工具有助于定位，比全局关键词匹配更精确。
    if server_prefix:
        siblings = [
            name for name in available_tools
            if name.startswith(server_prefix) and name != failed_tool
        ]
        if siblings:
            return siblings[:5]

    return [
        name for name in available_tools
        if name != failed_tool
        and any(kw in name.lower() for kw in kws)
    ][:5]


def get_failure_recovery_hint(
    failure_type: str,
    error_message: str,
    failed_tool_name: str,
    available_tools: Optional[List[str]] = None,
    *,
    retry_count: int = 0,
) -> str:
    """返回补充信息块（只补 LLM 从原文拿不到的策略信息）。

    retry_count: 该工具在同一任务内连续失败次数，达到阈值时追加换策略提醒。
    """
    lines: List[str] = []

    if failure_type == "TOOL_NOT_FOUND":
        similar = _find_similar_tools(failed_tool_name, available_tools)
        if similar:
            lines.append("当前可用的相似工具：")
            for name in similar[:5]:
                lines.append(f"  - {name}")

    strategy = _STRATEGY_HINTS.get(failure_type)
    if strategy:
        lines.append(strategy)

    # INVALID_PARAMS 原文已含参数名/缺失项，不重复；只补一句策略
    if failure_type == "INVALID_PARAMS":
        lines.append("请按错误提示修正参数名/必填项后重试，不要重复原参数。")

    if retry_count >= _RETRY_WARN_THRESHOLD:
        lines.append(
            f"⚠️ 该工具已连续失败 {retry_count} 次。请停止重试同一工具，"
            "换用其他工具或向用户说明无法完成。"
        )

    if not lines:
        return ""
    return "\n".join(lines) + "\n"


__all__ = [
    "classify_failure",
    "get_failure_recovery_hint",
    "_find_similar_tools",
]
