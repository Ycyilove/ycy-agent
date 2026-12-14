"""Agent workbench task and approval routes."""

import json
import logging
import os

import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

from core.task.service import with_sse_done
from core.task.modes import MODE_AGENT, validate_mode

logger = logging.getLogger(__name__)


def _resolve_workspace_paths(paths: List[str]) -> List[str]:
    """解析客户端传的 workspace 路径（用户指定模式）。

    规则：
        1. 必须是非空绝对路径（Windows: C:/... 或 /...；Unix: /...）
        2. 相对路径 → 400
        3. 不做白名单校验——安全由 DefaultPolicyEvaluator 的写操作审批兜底
    """
    resolved: List[str] = []
    for raw in paths or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        raw = raw.strip()

        if not os.path.isabs(raw):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"workspace 必须是绝对路径（如 D:/projects/foo）: {raw}"
                ),
            )

        candidate = os.path.abspath(raw)
        if not os.path.exists(candidate):
            logger.warning(
                "[workspace] 路径不存在，仍接受（用户可能稍后创建）: %s",
                candidate,
            )
        resolved.append(candidate)

    return resolved


def _parse_json_list(value: str, field_name: str) -> List[Any]:
    try:
        parsed = json.loads(value or '[]')
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=400, detail=f'{field_name} 格式无效') from error
    if not isinstance(parsed, list):
        raise HTTPException(status_code=400, detail=f'{field_name} 必须是数组')
    return parsed


def _parse_bool(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}


def create_agent_router(
    task_service_provider: Callable[[], Any],
    session_provider: Callable[[], Any],
) -> APIRouter:
    router = APIRouter()

    @router.post('/api/agent/tasks/stream')
    async def stream_agent_task(
        request: Request,
        message: str = Form(''),
        history: str = Form('[]'),
        mode: str = Form(MODE_AGENT),
        workspace: str = Form('[]'),
        session_id: Optional[str] = Form(None),
        task_id: Optional[str] = Form(None),
        auto_discover_mcp: str = Form('false'),
        files: Optional[List[UploadFile]] = File(None),
    ):
        try:
            mode = validate_mode(mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if not message.strip() and not files:
            raise HTTPException(status_code=400, detail='任务内容和附件不能同时为空')

        parsed_history = _parse_json_list(history, 'history')
        parsed_workspace_raw = _parse_json_list(workspace, 'workspace')
        parsed_auto_discover = _parse_bool(auto_discover_mcp, default=False)

        parsed_workspace = _resolve_workspace_paths(
            [str(p) for p in parsed_workspace_raw]
        )

        attachments = []
        for upload in files or []:
            attachments.append({
                'filename': upload.filename or 'attachment',
                'content_type': upload.content_type,
                'content': await upload.read(),
            })

        # --- 关键修改开始：包装生成器以捕获异常 ---
        async def safe_stream_generator():
            # 关键：在这里显式开启 Turn Context，确保它覆盖整个流过程
            from infra.debug_log.llm import begin_turn, end_turn
            
            # 尝试开始一个 Turn，如果已经开始了则跳过
            ctx = begin_turn(
                session_id=session_id, 
                task_id=task_id, 
                question=message[:100]
            )
            
            try:
                stream = task_service_provider().stream_task(
                    task_id=task_id,
                    message=message,
                    history=parsed_history,
                    mode=mode,
                    workspace=parsed_workspace,
                    session_id=session_id,
                    auto_discover_mcp=parsed_auto_discover,
                    attachments=attachments,
                )
                
                async for event in stream:
                    yield event
                    
            except Exception as e:
                logger.exception(f"[SSE] Critical error in task stream")
                error_payload = {
                    "type": "error",
                    "message": f"任务执行中断: {str(e)}",
                    "code": "stream_crashed"
                }
                yield f"data: {json.dumps(error_payload, ensure_ascii=False)}\n\n"
        # --- 关键修改结束 ---

        return StreamingResponse(
            with_sse_done(safe_stream_generator(), is_disconnected=request.is_disconnected),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
                'X-Accel-Buffering': 'no',
            },
        )
    
    @router.post('/api/agent/tasks/{task_id}/approve')
    async def approve_agent_task(
        request: Request,
        task_id: str,
        approval_id: str = Form(...),
        action: str = Form('deny'),
        session_id: str = Form(...),
    ):
        if action not in ('allow', 'allow-session', 'deny', 'allow-always'):
            raise HTTPException(status_code=400, detail='action 非法')

        # 校验 task 归属
        task = session_provider().get_task(task_id)
        if not task or task.get('session_id') != session_id:
            raise HTTPException(status_code=404, detail='任务不存在')


        stream = task_service_provider().stream_approval(
            task_id, approval_id, action
        )
        return StreamingResponse(
            with_sse_done(stream, is_disconnected=request.is_disconnected),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
                'X-Accel-Buffering': 'no',
            },
        )
        
    @router.get('/api/agent/tasks')
    async def list_agent_tasks(session_id: str):
        return {'status': 'success', 'tasks': session_provider().list_tasks(session_id)}

    @router.delete('/api/agent/tasks/{task_id}')
    async def delete_agent_task(task_id: str, session_id: str):
        # ── 安全：校验 task 归属 ──
        task = session_provider().get_task(task_id)
        if not task or task.get('session_id') != session_id:
            raise HTTPException(status_code=404, detail='任务不存在')
        deleted = session_provider().delete_task(task_id)
        if not deleted:
            raise HTTPException(status_code=404, detail='任务不存在')
        return {'status': 'success', 'deleted': True}

    return router