"""Executor: wraps ExecutionGateway and derives side events.

Owns file_log, trash, resource extraction, and approval request.
"""
from __future__ import annotations

import logging
import json
import re
import mimetypes
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from core.contracts import RunContext, ToolIntent, ToolOutcome

logger = logging.getLogger(__name__)

_VERB_ACTION = {
    "read": "read", "list": "read", "get": "read", "search": "read",
    "extract": "read", "download": "read",
    "write": "write", "edit": "write", "apply": "write", "create": "write",
    "convert": "write", "merge": "write", "split": "write",
    "move": "move", "rename": "move",
    "delete": "delete", "remove": "delete",
}
_VERB_NULL = {
    "run", "lint", "git", "mysql", "calculate", "add_time",
    "http", "check", "format_timestamp", "restore",
}
_ACTION_OVERRIDES = {"add_excel_sheet": "write", "add_time": None}
_PATH_KEYS = ("file_path", "old_path", "directory", "path", "output_path", "output_dir")


def _tool_path(params: dict) -> Optional[str]:
    for k in _PATH_KEYS:
        v = (params or {}).get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _infer_mcp_action(name: str) -> Optional[str]:
    if not name.startswith("mcp__"):
        return None
    base = name.rsplit("__", 1)[-1].lower()
    if any(k in base for k in ("write", "edit", "create", "append", "patch", "save", "update")):
        return "write"
    if any(k in base for k in ("move", "rename")):
        return "move"
    if any(k in base for k in ("delete", "remove", "unlink")):
        return "delete"
    if any(k in base for k in ("read", "list", "get", "search", "find", "stat", "info")):
        return "read"
    return None

def _infer_builtin_action(name: str) -> Optional[str]:
    if name in _ACTION_OVERRIDES:
        return _ACTION_OVERRIDES[name]
    if name in _VERB_NULL or name.startswith("knowledge_"):
        return None
    return _VERB_ACTION.get(name.split("_", 1)[0])


def _infer_action(name: str) -> Optional[str]:
    if name.startswith("mcp__"):
        return _infer_mcp_action(name)
    return _infer_builtin_action(name)

class Executor:
    def __init__(self, gateway, session_provider=None, approvals=None, memory_writer=None):
        self._gateway = gateway
        self._session = session_provider
        self._approvals = approvals if approvals is not None else getattr(gateway, "_approvals", None)
        self._memory_writer = memory_writer

    async def execute(self, intent: ToolIntent, ctx: RunContext, grant=None) -> ToolOutcome:
        outcome = await self._gateway.execute(intent, ctx, grant=grant)
        if self._memory_writer is not None and outcome.success:
            try:
                self._memory_writer.remember_tool_success(
                    ctx.session_id, intent.name,
                    dict(intent.params or {}), outcome.result,
                    origin=getattr(intent, "origin", "builtin"),
                )
            except Exception:
                logger.exception("[executor] remember_tool_success failed")
        return outcome

    async def request_approval(self, intent: ToolIntent, ctx: RunContext, step_id: str = "") -> dict:
        if self._approvals is None:
            return {
                "id": f"approval-{uuid.uuid4().hex}",
                "title": f"Approve tool: {intent.name}",
                "toolName": intent.name,
                "parameters": dict(intent.params or {}),
                "dangerLevel": "medium",
                "path": _tool_path(dict(intent.params or {})),
                "taskId": ctx.task_id,
                "stepId": step_id,
                "sessionId": ctx.session_id,
            }
        record = await self._approvals.request(intent, ctx)
        return {
            "id": record.approval_id,
            "title": f"Approve tool: {intent.name}",
            "toolName": intent.name,
            "parameters": dict(intent.params or {}),
            "dangerLevel": "medium",
            "path": _tool_path(dict(intent.params or {})),
            "taskId": ctx.task_id,
            "stepId": step_id,
            "sessionId": ctx.session_id,
        }

    def file_log_entry(self, intent: ToolIntent, outcome: ToolOutcome) -> Optional[dict]:
        action = _infer_action(intent.name)
        if not action:
            return None
        path = _tool_path(dict(intent.params or {}))
        if isinstance(outcome.result, dict):
            path = outcome.result.get("new_path") or path
        if not path:
            return None
        return {
            "id": f"log-{uuid.uuid4().hex}",
            "action": action,
            "path": path,
            "time": int(time.time() * 1000),
            "status": "success" if outcome.success else "failed",
        }

    def trash_item(self, intent: ToolIntent, outcome: ToolOutcome) -> Optional[dict]:
        if intent.name not in ("delete_file", "remove_file"):
            return None
        if not outcome.success or not isinstance(outcome.result, dict):
            return None
        trash_id = outcome.result.get("trash_id")
        if not trash_id:
            return None
        original_path = outcome.result.get("original_path") or _tool_path(dict(intent.params or {})) or ""
        return {
            "id": trash_id,
            "original_path": original_path,
            "original_name": os.path.basename(original_path) if original_path else "",
            "trash_path": outcome.result.get("new_path") or "",
            "deleted_at": "",
            "size": 0,
        }

    def persist_file_log(self, session_id: str, entry: dict) -> None:
        if self._session is None or not session_id or not entry:
            return
        try:
            memory = self._session()
            if hasattr(memory, "add_file_log"):
                memory.add_file_log(session_id, entry)
        except Exception:
            logger.exception("[executor] persist file_log failed")

    @staticmethod
    def resources_from_outcome(outcome: ToolOutcome) -> list:
        if not outcome.success or not isinstance(outcome.result, dict):
            return []
        declared = outcome.result.get("resources")
        if not isinstance(declared, list):
            return []
        out = []
        for item in declared:
            if not isinstance(item, dict):
                continue
            if item.get("id") and item.get("url"):
                out.append(item)
        return out
    def extract_resources(self, outcome, task_id="", session_id=""):
        return _extract_resources_impl(outcome, task_id=task_id, session_id=session_id)


# ===== migrated from service.py (P4-c-1) =====

def _looks_base64(s: str) -> bool:
    if not isinstance(s, str) or len(s) < 32:
        return False
    return bool(re.match(r"^[A-Za-z0-9+/=\s]+$", s[:256]))


def _dedup_resources(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out = []
    for r in items:
        rid = r.get("id")
        if not rid or rid in seen:
            continue
        seen.add(rid)
        out.append(r)

def _strip_bytes(obj: Any, _depth: int = 0) -> Any:
    """递归把 bytes 替换成占位字符串。

    与 json.dumps(default=str) 的分工：
    - _strip_bytes: bytes → "<binary N bytes>"（可读、可控长度）
    - default=str : 其他不可序列化对象（datetime、自定义类）→ str()
    两者**不能互相替代**：只留 default=str 会让大二进制变成
    几 MB 的 b'...'；只留 _strip_bytes 遇到 datetime 会抛。
    - dict / list / tuple 递归处理
    - 深度超限返回类型名，防止循环引用
    """
    if _depth > 10:
        return str(type(obj).__name__)
    if isinstance(obj, bytes):
        return f"<binary {len(obj)} bytes>"
    if isinstance(obj, dict):
        return {
            k: _strip_bytes(v, _depth + 1)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            _strip_bytes(v, _depth + 1)
            for v in obj
        ]
    if isinstance(obj, tuple):
        return tuple(
            _strip_bytes(v, _depth + 1)
            for v in obj
        )
    return obj


def _compact_tool_payload(payload: Any) -> str:
    """给 LLM 的工具返回摘要：优先 structuredContent，其次 content 文本。

    避免 MCP 的 content + structuredContent 双份同时进 prompt。
    """
    if isinstance(payload, dict):
        sc = payload.get("structuredContent")
        if sc is not None:
            try:
                return json.dumps(sc, ensure_ascii=False, default=str)
            except Exception:
                return str(sc)
        blocks = payload.get("content")
        if isinstance(blocks, list):
            texts = [
                b.get("text") for b in blocks
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
            ]
            if len(texts) == 1:
                return texts[0]
            if texts:
                return "\n".join(texts)
        try:
            return json.dumps(payload, ensure_ascii=False, default=str)
        except Exception:
            return str(payload)
    return str(payload)


def _extract_resources_impl(
    outcome,
    *,
    task_id: str = "",
    session_id: str = "",
) -> List[Dict[str, Any]]:
    """从工具返回里提取可展示资源。

    优先级：
        1. 显式声明（outcome.result["resources"]）→ 走契约
        2. 隐式提取（MCP content / new_path / columns+rows）→ 走 fallback

    所有资源统一走 resource_store，返回统一模型 dict。
    """
    if not outcome or not getattr(outcome, "success", False):
        return []

    from core.resource.store import (
        save_bytes, save_base64, save_file, save_table, save_text,
    )

    resources: List[Dict[str, Any]] = []
    payload = outcome.result
    if not isinstance(payload, dict):
        return []

    tool_name = outcome.intent.name

    # ── 1. 显式声明（新契约） ──
    declared = payload.get("resources")
    if isinstance(declared, list) and declared:
        for item in declared:
            if not isinstance(item, dict):
                continue
                
            # ── 新增：已带 id + url 的资源（如 search_knowledge 返回的）直接透传 ──
            if item.get("id") and item.get("url"):
                resources.append({
                    "id": item["id"],
                    "kind": item.get("kind") or "file",
                    "filename": item.get("filename") or f"{tool_name}_{item['id'][:8]}",
                    "mime": item.get("mime") or item.get("mime_type") or "",
                    "url": item["url"],
                    "source": item.get("source") or "rag",
                    "source_tool": tool_name,
                    "page_no": item.get("page_no"),
                    "size": item.get("size", 0),
                    # chunk_preview / chunk_filename 不下发前端
                })
                continue

            kind = item.get("kind")
            filename = item.get("filename") or f"{tool_name}_{kind}"
            mime = item.get("mime") or item.get("mime_type") or ""

            # 表格
            if kind == "table":
                cols = item.get("columns")
                rows = item.get("rows")
                if isinstance(cols, list) and isinstance(rows, list):
                    res = save_table(
                        cols, rows,
                        filename=filename,
                        source="tool",
                        source_tool=tool_name,
                        task_id=task_id,
                        session_id=session_id,
                    )
                    resources.append(res.to_dict())
                continue

            # 文件路径
            path = item.get("path") or item.get("file_path")
            if isinstance(path, str) and path:
                res = save_file(
                    path,
                    filename=filename,
                    mime=mime,
                    source="tool",
                    source_tool=tool_name,
                    task_id=task_id,
                    session_id=session_id,
                )
                if res is not None:
                    resources.append(res.to_dict())
                continue

            # bytes / base64 / 文本
            content = item.get("content")
            if isinstance(content, bytes):
                res = save_bytes(
                    content,
                    filename=filename,
                    mime=mime,
                    source="tool",
                    source_tool=tool_name,
                    task_id=task_id,
                    session_id=session_id,
                )
                if res is not None:
                    resources.append(res.to_dict())
            elif isinstance(content, str):
                if content.startswith("data:") or _looks_base64(content):
                    res = save_base64(
                        content,
                        filename=filename,
                        mime=mime,
                        source="tool",
                        source_tool=tool_name,
                        task_id=task_id,
                        session_id=session_id,
                    )
                else:
                    res = save_text(
                        content,
                        filename=filename,
                        source="tool",
                        source_tool=tool_name,
                        task_id=task_id,
                        session_id=session_id,
                    )
                if res is not None:
                    resources.append(res.to_dict())

        if resources:
            return _dedup_resources(resources)

    # ── 2. 隐式提取（fallback） ──

    # 2a0. search_knowledge 风格：chunks[i].resources
    chunks = payload.get("chunks")
    if isinstance(chunks, list):
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            chunk_resources = chunk.get("resources")
            if not isinstance(chunk_resources, list):
                continue
            for item in chunk_resources:
                if not isinstance(item, dict):
                    continue
                rid = item.get("id")
                url = item.get("url")
                if not rid or not url:
                    continue
                resources.append({
                    "id": rid,
                    "kind": item.get("kind") or "image",
                    "filename": item.get("filename") or "",
                    "mime": item.get("mime_type") or item.get("mime") or "",
                    "url": url,
                    "markdown": item.get("markdown") or "",
                    "page_no": item.get("page_no"),
                    "source": "rag",
                    "source_tool": tool_name,
                })

    # 2a. 旧 resources 字段（已带 url）
    listed = payload.get("resources")
    if isinstance(listed, list):
        for item in listed:
            if isinstance(item, dict) and item.get("url"):
                resources.append(item)

    # 2b. MCP content 数组
    content_blocks = payload.get("content")
    if isinstance(content_blocks, list):
        for idx, block in enumerate(content_blocks):
            if not isinstance(block, dict):
                continue
            btype = block.get("type")

            if btype == "image":
                data = block.get("data") or ""
                mime = block.get("mimeType") or "image/png"
                if not data:
                    continue
                ext = mimetypes.guess_extension(mime) or ".png"
                res = save_base64(
                    data,
                    filename=f"{tool_name}_{idx}{ext}",
                    mime=mime,
                    source="tool",
                    source_tool=tool_name,
                    task_id=task_id,
                    session_id=session_id,
                )
                if res is not None:
                    resources.append(res.to_dict())

            elif btype == "resource":
                res_block = block.get("resource") or {}
                uri = res_block.get("uri") or f"{tool_name}_{idx}"
                filename = uri.rsplit("/", 1)[-1] or f"resource_{idx}"
                mime = res_block.get("mimeType") or ""

                blob = res_block.get("blob")
                if blob:
                    res = save_base64(
                        blob,
                        filename=filename,
                        mime=mime,
                        source="tool",
                        source_tool=tool_name,
                        task_id=task_id,
                        session_id=session_id,
                    )
                    if res is not None:
                        resources.append(res.to_dict())
                    continue

                text = res_block.get("text")
                if text and isinstance(text, str):
                    res = save_text(
                        text,
                        filename=filename if "." in filename else f"{filename}.txt",
                        source="tool",
                        source_tool=tool_name,
                        task_id=task_id,
                        session_id=session_id,
                    )
                    if res is not None:
                        resources.append(res.to_dict())

    # 2c. 本地文件路径
    for key in ("new_path", "output_path"):
        path = payload.get(key)
        if not isinstance(path, str) or not path:
            continue
        res = save_file(
            path,
            source="tool",
            source_tool=tool_name,
            task_id=task_id,
            session_id=session_id,
        )
        if res is not None:
            resources.append(res.to_dict())

    # 2d. 表格（内置工具返回 columns+rows）
    columns = payload.get("columns")
    rows = payload.get("rows")
    if isinstance(columns, list) and isinstance(rows, list) and columns:
        res = save_table(
            columns, rows,
            filename=payload.get("filename") or tool_name,
            source="tool",
            source_tool=tool_name,
            task_id=task_id,
            session_id=session_id,
        )
        resources.append(res.to_dict())

    return _dedup_resources(resources)