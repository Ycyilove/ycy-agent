"""沙箱代码执行工具（E2B 云端 / 本地 Docker）。

后端由 infra.sandbox 统一管理：E2B 优先，失败回退 Docker，均无可用后端时
loader 会撤销本工具注册。保留本地的 dict 返回结构，兼容现有结果格式化链路。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict

from tools import tool
from infra.sandbox import get_backend, get_backend_name

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30


def is_backend_available() -> bool:
    """供 loader 在启动时判断是否注册本工具。"""
    return get_backend() is not None


@tool(
    name="run_python_code",
    description=(
        "在隔离沙箱中执行 Python 代码并返回 stdout/stderr。"
        "后端为 E2B 微 VM 或本地 Docker 容器（内核级隔离，无网络、非 root）。"
        "仅在沙箱后端可用时注册；不可用时本工具不会出现在工具目录中。"
    ),
    parameters={
        "code": {"type": "str", "description": "要执行的 Python 代码"},
        "timeout": {"type": "int", "description": "执行超时秒数，默认 30"},
    },
    required=["code"],
    examples=["run_python_code(code='print(2+2)')"],
    category="sandbox",
    danger_level="safe",
)
def run_python_code(code: str, timeout: int = _DEFAULT_TIMEOUT) -> Dict[str, Any]:
    start = time.time()
    backend = get_backend()
    if backend is None:
        return {
            "success": False,
            "error": "沙箱后端不可用，run_python_code 拒绝执行。请配置 E2B_API_KEY 或启动 Docker。",
            "exit_code": -1,
        }

    backend_name = getattr(backend, "name", get_backend_name())
    try:
        payload = backend.execute(code, timeout=timeout) or {}
        output = payload.get("output") or ""
        error = payload.get("error")
        success = bool(payload.get("success"))
        # 兼容本地原有 dict 结构，同时保留远程后端返回的诊断信息
        return {
            "success": success,
            "stdout": output,
            "stderr": error or "",
            "error": error,
            "exit_code": 0 if success else -1,
            "backend": backend_name,
            "execution_time": payload.get("execution_time", time.time() - start),
        }
    except Exception as exc:
        logger.exception("[sandbox] %s 执行失败", backend_name)
        return {
            "success": False,
            "error": f"{backend_name} 执行异常: {type(exc).__name__}: {exc}",
            "exit_code": -1,
            "backend": backend_name,
            "execution_time": time.time() - start,
        }
