"""工具管理路由（只读）。

⚠️ 安全说明：
    - /api/tools/execute 和 /api/tools/download 已删除：
      它们允许客户端传 confirmed=true 绕过审批，且不校验 danger_level
      与 workspace，是 RCE 后门。所有工具执行必须走
      /api/agent/tasks/stream -> engine -> ExecutionGateway -> DefaultPolicyEvaluator.
    - 本文件只保留只读接口：列表、详情、意图分析。
"""

import traceback
from typing import Any, Callable

from fastapi import APIRouter, Form, HTTPException


def create_tools_router(registry_provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/tools")
    async def list_tools():
        try:
            registry = registry_provider()
            tools_desc = registry.get_tool_descriptions()
            return {
                "status": "success",
                "tools": tools_desc,
                "count": len(tools_desc),
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @router.get("/api/tools/{tool_name}")
    async def get_tool_info(tool_name: str):
        try:
            registry = registry_provider()
            metadata = registry.get_metadata(tool_name)
            if not metadata:
                raise HTTPException(status_code=404, detail=f"工具不存在: {tool_name}")
            return {
                "status": "success",
                "tool": {
                    "name": metadata.name,
                    "description": metadata.description,
                    "parameters": metadata.parameters,
                    "category": metadata.category,
                    "danger_level": metadata.danger_level,
                    "examples": metadata.examples,
                    "origin": metadata.origin,
                    "capability_tags": list(getattr(metadata, "capability_tags", ()) or ()),
                    "generality": getattr(metadata, "generality", "specific") or "specific",
                    "essential_when": list(getattr(metadata, "essential_when", ()) or ()),
                    "idempotent": getattr(metadata, "idempotent", False),
                    "trust_level": getattr(metadata, "trust_level", 0),
                },
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    return router