"""Docker SDK 沙箱工具：Windows 原生可用的零成本代码执行沙箱。

前置：Docker Desktop 运行中，已切换到 Linux 容器模式。
安全：--network none + --read-only + --cap-drop ALL + --user nobody + tmpfs /tmp。
每次调用创建新容器，执行后自动删除。
"""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any, Dict, Optional

from tools import tool

logger = logging.getLogger(__name__)

_DEFAULT_IMAGE = os.getenv("DOCKER_SANDBOX_IMAGE", "python:3.12-slim")
_DEFAULT_TIMEOUT = int(os.getenv("DOCKER_SANDBOX_TIMEOUT", "120"))
_MEMORY_LIMIT = os.getenv("DOCKER_SANDBOX_MEMORY", "256m")
_CPU_LIMIT = float(os.getenv("DOCKER_SANDBOX_CPUS", "1.0"))


def _get_client():
    import docker
    return docker.from_env()


@tool(
    name="run_python_code",
    description=(
        "在隔离的 Docker 沙箱中运行 Python 代码并返回 stdout/stderr。"
        "适用于计算、数据处理、文件生成等任务。"
        "沙箱无网络访问、只读根文件系统、非 root 用户，每次调用创建新容器并自动删除。"
    ),
    parameters={
        "code": {"type": "str", "description": "要执行的 Python 代码"},
        "timeout": {"type": "int", "description": "执行超时秒数，默认 120"},
    },
    required=["code"],
    examples=["run_python_code(code='print(2+2)')"],
    category="sandbox",
    danger_level="high",
)
def run_python_code(code: str, timeout: int = _DEFAULT_TIMEOUT) -> Dict[str, Any]:
    client = None
    tmpdir = None
    try:
        import docker
        client = _get_client()

        # 把代码写到宿主机临时目录，挂载到容器 /work（只读）
        tmpdir = tempfile.mkdtemp(prefix="den_sbx_")
        script_path = os.path.join(tmpdir, "main.py")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(code)

        container = client.containers.run(
            _DEFAULT_IMAGE,
            command=["python3", "/work/main.py"],
            remove=False,
            detach=True,
            network_disabled=True,          # 无网络
            read_only=True,                 # 根文件系统只读
            tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},  # 可写 /tmp
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            user="nobody",
            mem_limit=_MEMORY_LIMIT,
            memswap_limit=_MEMORY_LIMIT,    # 禁止 swap
            nano_cpus=int(_CPU_LIMIT * 1_000_000_000),
            pids_limit=100,
            volumes={tmpdir: {"bind": "/work", "mode": "ro"}},
            working_dir="/work",
        )

        try:
            result = container.wait(timeout=timeout)
            exit_code = result.get("StatusCode", -1)
        except Exception:
            # 超时：kill 容器
            try:
                container.kill()
            except Exception:
                pass
            return {"success": False, "error": f"沙箱执行超时（{timeout}s）", "exit_code": -1}

        stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
        stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")

        return {
            "success": exit_code == 0,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
        }
    except ImportError:
        return {"success": False, "error": "docker Python 包未安装，请 pip install docker"}
    except Exception as exc:
        logger.exception("[sandbox_docker] run failed")
        return {"success": False, "error": f"Docker 沙箱失败: {exc}"}
    finally:
        # 清理容器和临时目录
        if client is not None:
            try:
                for c in client.containers.list(all=True, filters={"ancestor": _DEFAULT_IMAGE}):
                    if c.status == "created" or c.status == "exited":
                        try:
                            c.remove(force=True)
                        except Exception:
                            pass
            except Exception:
                pass
        if tmpdir and os.path.isdir(tmpdir):
            import shutil
            try:
                shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass