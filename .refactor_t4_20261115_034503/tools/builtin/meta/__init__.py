"""Read a previously offloaded tool result. task_id is injected by TaskEngine."""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from core.task.tool_result_store import load_tool_result
from tools import get_registry

logger = logging.getLogger(__name__)

READ_TOOL_RESULT_PARAMETERS: Dict[str, Any] = {
    "result_id": {
        "type": "string",
        "description": "result_id returned by the previous tool (e.g. tr-03-a1b2c3d4)",
    },
    "filename": {
        "type": "string",
        "description": "Optional: only read chunks of this filename",
    },
    "chunk_index": {
        "type": "integer",
        "description": "Chunk page: start index (0-based), default 0",
    },
    "chunk_count": {
        "type": "integer",
        "description": "Chunk page: max chunks, default 3",
    },
    "char_offset": {
        "type": "integer",
        "description": "Char page: offset, default 0",
    },
    "char_limit": {
        "type": "integer",
        "description": "Char page: max chars, default 4000",
    },
}

_TASK_ID_CTX = {"task_id": ""}


def set_task_context(task_id: str) -> None:
    _TASK_ID_CTX["task_id"] = task_id or ""


def read_tool_result(
    result_id: str,
    filename: Optional[str] = None,
    chunk_index: int = 0,
    chunk_count: int = 3,
    char_offset: int = 0,
    char_limit: int = 4000,
    **legacy,
) -> Dict[str, Any]:
    task_id = _TASK_ID_CTX.get("task_id") or ""
    if not task_id:
        return {"success": False, "error": "task context not available"}
    if "start_index" in legacy:
        chunk_index = int(legacy["start_index"])
        char_offset = int(legacy["start_index"])
    if "limit" in legacy:
        chunk_count = int(legacy["limit"])
        char_limit = int(legacy["limit"]) * 2000
    payload = load_tool_result(task_id, result_id)
    if payload is None:
        return {"success": False, "error": f"result_id {result_id} not found for current task"}
    chunks = payload.get("chunks") if isinstance(payload, dict) else None
    if isinstance(chunks, list):
        if filename:
            chunks = [c for c in chunks if isinstance(c, dict) and c.get("filename") == filename]
        sliced = chunks[chunk_index: chunk_index + max(1, chunk_count)]
        return {
            "success": True,
            "result_id": result_id,
            "filename": filename,
            "chunk_index": chunk_index,
            "returned": len(sliced),
            "total": len(chunks),
            "chunks": sliced,
        }
    try:
        text = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        text = str(payload)
    start = max(0, char_offset)
    end = start + max(1, char_limit)
    return {
        "success": True,
        "result_id": result_id,
        "char_offset": start,
        "returned_chars": len(text[start:end]),
        "total_chars": len(text),
        "content": text[start:end],
    }


get_registry().register_callable(
    read_tool_result,
    name="read_tool_result",
    description=(
        "Read the full content of a previously offloaded tool result. "
        "Use when a tool returned a result_id or handle."
    ),
    parameters=READ_TOOL_RESULT_PARAMETERS,
    required=["result_id"],
    category="knowledge_read",
    danger_level="safe",
    idempotent=True,
)