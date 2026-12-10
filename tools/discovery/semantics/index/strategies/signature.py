"""能力签名一致性校验（P2-1）。

目的：解决"语义相似但能力不兼容"的错选——
例如用户问"读本地 sqlite 日志"，语义召回可能捞到"读 mysql""读 csv"，
它们的描述都含"读/日志/数据库"，但底层协议与存储不兼容。

校验规则（保守，避免误伤）：
    1. 工具无签名 → 放行（兼容未标注的工具）
    2. 需求无签名约束 → 放行
    3. domain 冲突（都非 unknown 且不等）→ 剔除
    4. protocol 冲突（都非空且不等）→ 剔除
    5. input_formats 与需求格式无交集 → 降权（不剔除，因可能转换）

需求签名可由 goal 关键词推断（infer_from_goal），也可由上游显式传入。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 协议/存储关键词 → 签名
_PROTOCOL_PATTERNS: Dict[str, Tuple[str, ...]] = {
    "sqlite": (r"\bsqlite\b", r"\.db\b", r"\.sqlite3\b"),
    "mysql": (r"\bmysql\b",),
    "postgresql": (r"\bpostgres(?:ql)?\b",),
    "mongodb": (r"\bmongo(?:db)?\b",),
    "redis": (r"\bredis\b",),
    "http": (r"\bhttps?://", r"\bapi\b", r"\brest\b"),
    "local_file": (r"本地文件", r"local file", r"\.txt\b", r"\.pdf\b", r"\.docx\b"),
}

# 领域关键词
_DOMAIN_PATTERNS: Dict[str, Tuple[str, ...]] = {
    "database": (r"数据库", r"\bdb\b", r"查询表", r"sql"),
    "storage": (r"对象存储", r"云存储", r"oss", r"s3"),
    "document": (r"文档", r"pdf", r"docx", r"excel"),
    "system": (r"进程", r"系统信息", r"cpu", r"gpu", r"内存"),
}


def infer_from_goal(goal: str) -> Dict[str, Any]:
    """从 goal 推断需求签名（保守：只在高置信关键词命中时填充）。"""
    if not goal:
        return {}
    low = goal.lower()
    sig: Dict[str, Any] = {}
    for domain, pats in _DOMAIN_PATTERNS.items():
        if any(re.search(p, low) for p in pats):
            sig["domain"] = domain
            break
    protocols = []
    for proto, pats in _PROTOCOL_PATTERNS.items():
        if any(re.search(p, low) for p in pats):
            protocols.append(proto)
    if len(protocols) == 1:  # 多个协议命中说明意图模糊，不约束
        sig["protocol"] = protocols[0]
    return sig


def check_compatibility(
    tool_sig: Dict[str, Any],
    required_sig: Dict[str, Any],
) -> Tuple[bool, str, float]:
    """校验工具签名与需求签名的一致性。

    返回 (是否放行, 原因, 权重建议)。
    权重 1.0=正常，0.3=降权，0.0=剔除。
    """
    if not tool_sig or not required_sig:
        return True, "未声明签名，放行", 1.0

    tool_domain = (tool_sig.get("domain") or "").lower()
    req_domain = (required_sig.get("domain") or "").lower()
    if tool_domain and req_domain and tool_domain != req_domain:
        return False, f"领域冲突: 工具={tool_domain} 需求={req_domain}", 0.0

    tool_proto = (tool_sig.get("protocol") or "").lower()
    req_proto = (required_sig.get("protocol") or "").lower()
    if tool_proto and req_proto and tool_proto != req_proto:
        return False, f"协议冲突: 工具={tool_proto} 需求={req_proto}", 0.0

    # 输入格式：无交集降权（可能通过转换兼容）
    tool_fmts = set(tool_sig.get("input_formats") or ())
    req_fmts = set(required_sig.get("input_formats") or ())
    if tool_fmts and req_fmts and not (tool_fmts & req_fmts):
        return True, "输入格式不匹配，降权", 0.3

    return True, "签名兼容", 1.0


__all__ = ["infer_from_goal", "check_compatibility"]
