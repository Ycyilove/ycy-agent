"""落盘注册表 + 统一清理入口。

背景（架构诊断 §2.6）：
    落盘位置散落在 data/、logs/、infra/、根目录，无统一声明与生命周期管理。
    tool_results、logs/llm、sessions.db 持续累积无清理。

本模块提供：
    - REGISTRY：所有落盘位置的集中声明（路径 / 用途 / 写入方 / TTL / 可否清理）
    - scan()：盘点实际磁盘状态（只读）
    - cleanup_expired()：按 TTL 清理过期文件（默认 dry_run=True，安全）

⚠️ 安全：
    - 只清理 REGISTRY 中明确标注 cleanable=True 的目录
    - 默认 dry_run，必须显式 dry_run=False 才真正删除
    - 删除用 os.remove（单文件），绝不递归删目录
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class PersistenceEntry:
    """一个落盘位置的声明。"""

    key: str
    rel_path: str
    purpose: str
    writer: str
    ttl_days: Optional[int]       # None = 不自动清理
    cleanable: bool
    pattern: str = "*"            # 匹配的文件 glob


REGISTRY: List[PersistenceEntry] = [
    PersistenceEntry(
        "tool_results", "data/tool_results", "大工具结果句柄化（缓解上下文截断）",
        "core/task/tool_result_store.py", ttl_days=7, cleanable=True,
        pattern="*.json",
    ),
    PersistenceEntry(
        "mem0_qdrant", "data/mem0_qdrant", "结构化记忆向量库",
        "core/memory/mem0_layer.py", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "sessions_db", "data/sessions.db", "会话全量消息",
        "core/memory/session.py", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "mcp_intent_index", "data/mcp_intent_index", "MCP 语义索引",
        "tools/mcp_intent_index.py", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "capability_index", "data/capability_index", "能力混合检索索引",
        "tools/capability/index.py", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "bm25_cache", "data/bm25_cache", "BM25 倒排缓存",
        "rag/", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "resources", "data/resources", "业务资源文件",
        "core/resource/store.py", ttl_days=None, cleanable=False,
    ),
    PersistenceEntry(
        "llm_logs", "logs/llm", "每轮 LLM 调用可观测记录",
        "infra/debug_log / observability", ttl_days=30, cleanable=True,
        pattern="*.json",
    ),
    PersistenceEntry(
        "mem0_logs", "logs/mem0", "记忆链路调试日志",
        "infra/debug_log/mem0", ttl_days=30, cleanable=True,
        pattern="*.jsonl",
    ),
]


def _abs(entry: PersistenceEntry) -> str:
    return os.path.join(_PROJECT_ROOT, entry.rel_path)


def scan() -> List[Dict[str, Any]]:
    """只读盘点：返回每个注册项的实际状态。"""
    import glob

    out: List[Dict[str, Any]] = []
    for entry in REGISTRY:
        path = _abs(entry)
        info: Dict[str, Any] = {
            "key": entry.key,
            "rel_path": entry.rel_path,
            "purpose": entry.purpose,
            "writer": entry.writer,
            "ttl_days": entry.ttl_days,
            "cleanable": entry.cleanable,
            "exists": False,
            "file_count": 0,
            "total_bytes": 0,
        }
        if os.path.isfile(path):
            info["exists"] = True
            info["file_count"] = 1
            info["total_bytes"] = os.path.getsize(path)
        elif os.path.isdir(path):
            info["exists"] = True
            files = glob.glob(os.path.join(path, "**", entry.pattern), recursive=True)
            info["file_count"] = len(files)
            info["total_bytes"] = sum(
                os.path.getsize(f) for f in files if os.path.isfile(f)
            )
        out.append(info)
    return out


def cleanup_expired(
    *,
    dry_run: bool = True,
    now: Optional[float] = None,
    keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """按 TTL 清理过期文件。

    仅处理 cleanable=True 且配置了 ttl_days 的注册项。
    默认 dry_run=True —— 只返回将要删除的清单，不做任何删除。
    """
    import glob

    now = now if now is not None else time.time()
    target_keys = set(keys) if keys else None
    result: Dict[str, Any] = {
        "dry_run": dry_run,
        "scanned": 0,
        "expired": 0,
        "removed": 0,
        "failed": 0,
        "items": [],
    }

    for entry in REGISTRY:
        if target_keys and entry.key not in target_keys:
            continue
        if not entry.cleanable or entry.ttl_days is None:
            continue

        path = _abs(entry)
        if not os.path.isdir(path):
            continue

        cutoff = now - entry.ttl_days * 86400
        pattern = os.path.join(path, "**", entry.pattern)
        files = glob.glob(pattern, recursive=True)
        expired_files = [
            f for f in files
            if os.path.isfile(f) and os.path.getmtime(f) < cutoff
        ]
        result["scanned"] += len(files)
        result["expired"] += len(expired_files)

        item = {"key": entry.key, "expired_count": len(expired_files), "removed": 0}
        for f in expired_files:
            if dry_run:
                continue
            try:
                os.remove(f)
                item["removed"] += 1
                result["removed"] += 1
            except Exception:
                logger.exception("[persistence] remove failed: %s", f)
                result["failed"] += 1
        result["items"].append(item)

    return result


__all__ = ["REGISTRY", "PersistenceEntry", "scan", "cleanup_expired"]
