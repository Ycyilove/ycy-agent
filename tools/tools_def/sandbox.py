"""沙箱代码执行工具（E2B 云端 / 本地 Docker）。

安全设计：
    - 只使用内核级隔离的后端（E2B 微 VM 或 Docker 容器），
      绝不使用本地 exec()——属性链逃逸（().__class__.__bases__[0]...）等同 RCE。
    - 后端不可用 → 工具不注册（见 tools/loader.py），模型无法调用。
    - 后端执行失败 → 直接返回失败，不降级到不安全路径。

后端选择由 infra/sandbox.py 统一管理，启动时打印当前生效的后端：
    [sandbox] ✅ 后端已生效: E2B(...) 或 Docker(...)
    [sandbox] ⚠ 无可用沙箱 → run_python_code 不会注册
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from .. import tool
from infra.sandbox import get_backend as _get_backend
from infra.sandbox import get_backend_name as _get_backend_name

logger = logging.getLogger(__name__)


class ExecutionResult:
    """执行结果容器（保留，供 task_service 等旧引用兼容）。"""

    def __init__(self, success: bool, output: str = "", error: str = None,
                 execution_time: float = 0.0):
        self.success = success
        self.output = output
        self.error = error
        self.execution_time = execution_time

    def __str__(self) -> str:
        if self.success:
            return f"[执行成功 | {self.execution_time:.3f}s]\n{self.output}"
        return (
            f"[执行失败 | {self.execution_time:.3f}s]\n"
            f"错误: {self.error}\n{self.output}"
        )


def is_backend_available() -> bool:
    """沙箱后端是否可用（供 loader 条件注册）。"""
    return _get_backend() is not None


@tool(
    name="run_python_code",
    description=(
        "在隔离沙箱中执行 Python 代码，支持数学运算、数据处理、字符串操作。"
        "后端为 E2B 云端沙箱或本地 Docker 容器（内核级隔离）。"
        "**仅在沙箱后端可用时注册**；不可用时本工具不会出现在工具目录里。"
        "沙箱禁止访问宿主文件系统与网络。"
    ),
    parameters={
        "code": {"type": "str", "description": "要执行的Python代码"},
        "timeout": {"type": "int", "description": "执行超时时间（秒），默认10秒"},
    },
    required=["code"],
    examples=[
        "run_python_code(code='print(1+2+3)')",
        "run_python_code(code='result = [x**2 for x in range(10)]; print(sum(result))')",
    ],
    category="sandbox",
    danger_level="safe",
)
def run_python_code(code: str, timeout: int = 10) -> ExecutionResult:
    """在隔离沙箱中执行 Python 代码。"""
    import time
    start_time = time.time()

    backend = _get_backend()
    if backend is None:
        return ExecutionResult(
            success=False,
            error=(
                "沙箱后端不可用，run_python_code 拒绝执行。"
                "请改用 read_csv / write_excel / read_pdf_text 等专用工具，"
                "或配置 E2B_API_KEY / 安装并启动 Docker 后重启。"
            ),
            execution_time=time.time() - start_time,
        )

    backend_name = getattr(backend, "name", _get_backend_name())
    try:
        payload = backend.execute(code, timeout=timeout)
        return ExecutionResult(
            success=payload["success"],
            output=payload["output"],
            error=payload["error"],
            execution_time=payload["execution_time"],
        )
    except Exception as exc:
        logger.exception("[sandbox] %s 执行失败", backend_name)
        return ExecutionResult(
            success=False,
            error=f"{backend_name} 执行异常: {type(exc).__name__}: {exc}",
            execution_time=time.time() - start_time,
        )


__all__ = ["ExecutionResult", "is_backend_available", "run_python_code"]
