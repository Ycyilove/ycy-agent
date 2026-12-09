"""沙箱后端：E2B 云端 / 本地 Docker / 无沙箱（拒绝执行）。

设计（2026-12-07 重构）：
    - 后端选择优先级：显式配置 > E2B（有 key） > Docker（可用） > 无沙箱
    - **关键修复**：原实现日志声称"回退本地沙箱"，但 local 模式实际返回 None，
      根本没有本地沙箱——这是"承诺了但没做"的致命不一致。现在 local 模式
      会真正尝试启用 Docker 沙箱，并在启动时清晰打印当前生效的后端。
    - 绝不做本地 exec() 回退：属性链逃逸（().__class__.__bases__[0]...）等同 RCE。
      Docker 提供内核级隔离，是安全的本地执行方式。

对外接口（保持不变）：
    get_backend() -> Optional[SandboxBackend]   # 当前生效的后端
    E2BBackend / DockerBackend.execute(code, timeout) -> dict
    get_backend_name() -> str                    # 当前后端名（供日志/API）
    close_backend() -> None

后端状态打印（启动时会看到）：
    [sandbox] 后端=E2B(template=base) 已就绪
    [sandbox] 后端=Docker(image=python:3.11-slim) 已就绪
    [sandbox] ⚠ 无可用沙箱（E2B 未配置 + Docker 不可用）→ run_python_code 不会注册
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Any, Dict, Optional

from core import ports

logger = logging.getLogger(__name__)


def _cfg():
    """运行时配置。未注入时降级返回默认值（infra import 期还没注入）。"""
    cfg = ports.get_config()
    if cfg is None:
        import types
        return types.SimpleNamespace(
            SANDBOX_BACKEND="local",
            E2B_API_KEY="",
            E2B_TEMPLATE="base",
            DOCKER_IMAGE="python:3.11-slim",
            DOCKER_MEMORY="512m",
            DOCKER_CPU=1.0,
            DOCKER_NETWORK="none",
            DOCKER_TIMEOUT=30,
        )
    return cfg


def _cfg_attr(name: str, default: Any) -> Any:
    """安全读取配置项：未定义时返回默认值（兼容旧 config 模块）。"""
    return getattr(_cfg(), name, default)


# ── 后端实例状态 ──
_backend: Optional[Any] = None
_backend_name: str = "none"
_initialized: bool = False
_init_reason: str = ""


# ═════════════════════════════════════════════════════════════
# E2B 后端（云端）
# ═════════════════════════════════════════════════════════════

class E2BBackend:
    """E2B Code Interpreter 沙箱封装。"""

    name = "E2B"

    def __init__(self, api_key: str, template: str = "base"):
        from e2b_code_interpreter import Sandbox
        self._sandbox = Sandbox.create(template=template, api_key=api_key)
        self._template = template
        logger.info(
            "[sandbox] E2B 容器创建: template=%s id=%s",
            template, getattr(self._sandbox, "sandbox_id", "(unknown)"),
        )

    def execute(self, code: str, timeout: int = 10) -> Dict[str, Any]:
        start = time.time()
        try:
            execution = self._sandbox.run_code(code, timeout=timeout)
        except Exception as exc:
            logger.exception("[sandbox] E2B run_code 失败")
            return {
                "success": False, "output": "",
                "error": f"{type(exc).__name__}: {exc}",
                "execution_time": time.time() - start,
            }

        stdout = "".join(execution.logs.stdout or [])
        stderr = "".join(execution.logs.stderr or [])
        error_obj = execution.error
        if error_obj is None:
            success, error_msg = True, None
        else:
            success = False
            error_msg = (
                getattr(error_obj, "traceback", None)
                or getattr(error_obj, "value", None)
                or getattr(error_obj, "name", None)
                or str(error_obj)
            )
        output = stdout
        if stderr:
            output += "\n[stderr]: " + stderr
        return {
            "success": success,
            "output": output.strip() if output.strip() else "代码执行完成（无输出）",
            "error": error_msg,
            "execution_time": time.time() - start,
        }

    def close(self) -> None:
        try:
            self._sandbox.close()
            logger.info("[sandbox] E2B 容器已关闭")
        except Exception:
            logger.exception("[sandbox] E2B 关闭失败")


# ═════════════════════════════════════════════════════════════
# Docker 后端（本地，内核级隔离）
# ═════════════════════════════════════════════════════════════

class DockerBackend:
    """本地 Docker 沙箱。

    安全设计：
        - 每次 execute 创建**临时容器**，执行完即删除 → 无跨任务状态污染
        - --network none：禁止网络访问（防数据外泄 / SSRF）
        - --read-only：只读根文件系统（防持久化篡改）
        - --memory / --cpus：资源限制（防 DoS）
        - --user 65534:65534：非 root 运行
        - --tmpfs /tmp：仅临时目录可写
        - 代码通过 stdin 传给 `python -`，不落盘到宿主
    """

    name = "Docker"

    def __init__(
        self,
        image: str = "python:3.11-slim",
        memory: str = "512m",
        cpus: float = 1.0,
        network: str = "none",
        pull_timeout: int = 30,
    ):
        self.image = image
        self.memory = memory
        self.cpus = cpus
        self.network = network
        self._mode = self._detect_mode()
        self._ensure_image(pull_timeout)
        logger.info(
            "[sandbox] Docker 后端就绪: image=%s mode=%s memory=%s cpus=%s network=%s",
            self.image, self._mode, self.memory, self.cpus, self.network,
        )

    @staticmethod
    def _detect_mode() -> str:
        """检测 Docker 可用方式：python SDK 优先，CLI 次之。"""
        try:
            import docker  # noqa: F401
            # 验证 daemon 可达
            client = docker.from_env()
            client.ping()
            client.close()
            return "sdk"
        except Exception:
            pass
        if shutil.which("docker"):
            try:
                r = subprocess.run(
                    ["docker", "info", "--format", "{{.ServerVersion}}"],
                    capture_output=True, text=True, timeout=8,
                )
                if r.returncode == 0:
                    return "cli"
            except Exception:
                pass
        raise RuntimeError(
            "Docker 不可用：未安装 docker Python SDK，且 docker CLI 不存在或 daemon 未运行。"
        )

    def _ensure_image(self, timeout: int) -> None:
        """确保镜像存在；不存在则尝试拉取（有超时）。"""
        if self._mode == "sdk":
            import docker
            client = docker.from_env()
            try:
                client.images.get(self.image)
                logger.info("[sandbox] Docker 镜像已存在: %s", self.image)
            except Exception:
                logger.info("[sandbox] 拉取 Docker 镜像: %s", self.image)
                try:
                    client.images.pull(self.image)
                except Exception as exc:
                    client.close()
                    raise RuntimeError(
                        f"Docker 镜像 {self.image} 不可用且拉取失败: {exc}"
                    ) from exc
            client.close()
        else:
            r = subprocess.run(
                ["docker", "image", "inspect", self.image],
                capture_output=True, text=True, timeout=8,
            )
            if r.returncode != 0:
                logger.info("[sandbox] 拉取 Docker 镜像: %s", self.image)
                r = subprocess.run(
                    ["docker", "pull", self.image],
                    capture_output=True, text=True, timeout=timeout,
                )
                if r.returncode != 0:
                    raise RuntimeError(
                        f"Docker 镜像 {self.image} 拉取失败: {r.stderr[:200]}"
                    )

    def _run_args(self, container_name: str, command: Optional[List[str]] = None) -> list:
        """构造安全的 docker run 参数。

        容器名由调用方生成并追踪，超时可显式清理（--rm 在 CLI 被 kill 时
        可能来不及删除容器，需兜底）。
        command: 容器内执行的命令，默认 ["python", "-"]（代码从 stdin 导入）。
        """
        cmd = command if command is not None else ["python", "-"]
        return [
            "run", "--rm", "-i",
            "--network", self.network,
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "--memory", self.memory,
            "--cpus", str(self.cpus),
            "--user", "65534:65534",
            "--pids-limit", "100",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTHONUNBUFFERED=1",
            "--name", container_name,
            self.image,
        ] + cmd

    def execute(self, code: str, timeout: int = 10) -> Dict[str, Any]:
        """在临时容器中执行代码，返回与 ExecutionResult 对齐的 dict。

        统一走 CLI 路径：SDK 的 attach_socket 依赖私有属性 sock._sock，
        跨 docker-py 版本行为不一致且易挂起；CLI 的 `docker run --rm -i` 稳定可靠。
        SDK 仅用于可用性检测（_detect_mode）。
        """
        start = time.time()
        # 加上容器启动开销的余量
        real_timeout = max(timeout + _cfg_attr("DOCKER_TIMEOUT", 30), timeout)
        try:
            result = self._execute_cli(code, real_timeout)
            result["execution_time"] = time.time() - start
            return result
        except subprocess.TimeoutExpired:
            logger.warning("[sandbox] Docker 执行超时 (%ss)", real_timeout)
            # subprocess 被 kill 时 docker CLI 可能来不及执行 --rm，
            # 兜底清理所有本后端创建的残留容器（按命名前缀）
            self._cleanup_leftovers()
            return {
                "success": False,
                "output": "",
                "error": f"代码执行超时（{real_timeout}s，含容器启动）",
                "execution_time": time.time() - start,
            }
        except Exception as exc:
            logger.exception("[sandbox] Docker 执行失败")
            return {
                "success": False,
                "output": "",
                "error": f"Docker 执行异常: {type(exc).__name__}: {exc}",
                "execution_time": time.time() - start,
            }

    def _execute_cli(self, code: str, timeout: int) -> Dict[str, Any]:
        container_name = f"agent-sandbox-{uuid.uuid4().hex[:12]}"
        args = ["docker"] + self._run_args(container_name)
        r = subprocess.run(
            args,
            input=code.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
        output = r.stdout.decode("utf-8", errors="replace")
        stderr = r.stderr.decode("utf-8", errors="replace")
        if stderr:
            output += "\n[stderr]: " + stderr
        return {
            "success": r.returncode == 0,
            "output": output.strip() or "代码执行完成（无输出）",
            "error": None if r.returncode == 0 else f"代码执行失败（退出码 {r.returncode}）",
            "container": container_name,
        }

    def execute_command(
        self, cmd: List[str], timeout: int = 10,
    ) -> Dict[str, Any]:
        """在隔离容器中执行一条命令（非 Python 代码）。

        与 execute() 共享全部安全参数（网络隔离/只读/资源限制/非 root），
        差别只是容器内命令由调用方指定（如 ["ls", "-la", "/tmp"]）。
        """
        start = time.time()
        real_timeout = max(timeout + _cfg_attr("DOCKER_TIMEOUT", 30), timeout)
        container_name = f"agent-sandbox-{uuid.uuid4().hex[:12]}"
        try:
            args = ["docker"] + self._run_args(container_name, command=cmd)
            r = subprocess.run(
                args, capture_output=True, timeout=real_timeout,
            )
            output = r.stdout.decode("utf-8", errors="replace")
            stderr = r.stderr.decode("utf-8", errors="replace")
            if stderr:
                output += "\n[stderr]: " + stderr
            return {
                "success": r.returncode == 0,
                "output": output.strip() or "命令执行完成（无输出）",
                "error": None if r.returncode == 0 else f"命令退出码 {r.returncode}",
                "execution_time": time.time() - start,
                "container": container_name,
            }
        except subprocess.TimeoutExpired:
            self._cleanup_leftovers()
            return {
                "success": False,
                "output": "",
                "error": f"命令执行超时（{real_timeout}s，含容器启动）",
                "execution_time": time.time() - start,
            }
        except Exception as exc:
            logger.exception("[sandbox] Docker 命令执行失败")
            return {
                "success": False,
                "output": "",
                "error": f"Docker 命令执行异常: {type(exc).__name__}: {exc}",
                "execution_time": time.time() - start,
            }

    def _cleanup_leftovers(self) -> None:
        """清理本后端创建的残留容器（超时兜底）。

        只清理 agent-sandbox-* 前缀的容器，不碰用户其它容器。
        """
        try:
            # 列出所有容器（含停止的），按名字过滤
            r = subprocess.run(
                ["docker", "ps", "-a", "--filter", "name=agent-sandbox-",
                 "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=8,
            )
            if r.returncode != 0:
                return
            names = [n.strip() for n in r.stdout.splitlines() if n.strip()]
            if not names:
                return
            logger.warning("[sandbox] 清理 %d 个残留沙箱容器", len(names))
            for name in names:
                subprocess.run(
                    ["docker", "rm", "-f", name],
                    capture_output=True, timeout=5,
                )
        except Exception:
            logger.exception("[sandbox] 残留容器清理失败")

    def close(self) -> None:
        """关闭后端：清理本实例的残留容器。"""
        self._cleanup_leftovers()
        logger.info("[sandbox] Docker 后端关闭（残留容器已清理）")


# ═════════════════════════════════════════════════════════════
# 后端选择与生命周期
# ═════════════════════════════════════════════════════════════

def get_backend() -> Optional[Any]:
    """按配置与可用性返回当前沙箱后端。

    优先级：
        1. SANDBOX_BACKEND=e2b 且 key 有效 → E2B
        2. SANDBOX_BACKEND=docker 或 local → Docker（可用时）
        3. 都不可用 → None（run_python_code 不注册）
    """
    global _backend, _initialized, _backend_name, _init_reason

    if _initialized:
        return _backend

    _initialized = True
    mode = str(_cfg_attr("SANDBOX_BACKEND", "local")).lower()

    # 1) 显式 E2B
    if mode == "e2b":
        key = _cfg_attr("E2B_API_KEY", "")
        if key:
            try:
                _backend = E2BBackend(
                    api_key=key,
                    template=_cfg_attr("E2B_TEMPLATE", "base"),
                )
                _backend_name = "E2B"
                logger.info(
                    "[sandbox] ✅ 后端已生效: E2B(template=%s)",
                    _cfg_attr("E2B_TEMPLATE", "base"),
                )
                return _backend
            except Exception as exc:
                _init_reason = f"E2B 初始化失败: {exc}"
                logger.warning("[sandbox] %s，尝试 Docker 回退", _init_reason)
        else:
            _init_reason = "E2B_API_KEY 未配置"
            logger.warning("[sandbox] %s，尝试 Docker 回退", _init_reason)

    # 2) Docker（docker/local 模式，以及 E2B 失败后的回退路径）
    #    注意：E2B 初始化失败时 mode 仍是 "e2b"，必须允许此处回退，
    #    否则日志说"尝试 Docker 回退"却不执行（修复日志与实现不一致）。
    if mode in ("docker", "local", "e2b"):
        try:
            _backend = DockerBackend(
                image=_cfg_attr("DOCKER_IMAGE", "python:3.11-slim"),
                memory=_cfg_attr("DOCKER_MEMORY", "512m"),
                cpus=float(_cfg_attr("DOCKER_CPU", 1.0)),
                network=_cfg_attr("DOCKER_NETWORK", "none"),
            )
            _backend_name = "Docker"
            logger.info(
                "[sandbox] ✅ 后端已生效: Docker(image=%s, network=%s, memory=%s, cpus=%s)",
                _cfg_attr("DOCKER_IMAGE", "python:3.11-slim"),
                _cfg_attr("DOCKER_NETWORK", "none"),
                _cfg_attr("DOCKER_MEMORY", "512m"),
                _cfg_attr("DOCKER_CPU", 1.0),
            )
            return _backend
        except Exception as exc:
            _init_reason = f"Docker 不可用: {exc}"
            logger.warning("[sandbox] %s", _init_reason)

    # 3) 无沙箱
    _backend = None
    _backend_name = "none"
    logger.warning(
        "[sandbox] ⚠ 无可用沙箱（%s）→ run_python_code 工具将不会注册。"
        "请配置 E2B_API_KEY 或安装并启动 Docker。",
        _init_reason or f"未配置可用后端 (mode={mode})",
    )
    return None


def get_backend_name() -> str:
    """返回当前生效的后端名（E2B / Docker / none）。"""
    if not _initialized:
        get_backend()
    return _backend_name


def get_backend_status() -> Dict[str, Any]:
    """返回后端状态（供 /api 查询与诊断）。"""
    if not _initialized:
        get_backend()
    return {
        "backend": _backend_name,
        "available": _backend is not None,
        "reason": _init_reason,
        "configured_mode": str(_cfg_attr("SANDBOX_BACKEND", "local")),
    }


def close_backend() -> None:
    """lifespan 关闭时调用。"""
    global _backend, _initialized, _backend_name
    if _backend is not None:
        try:
            _backend.close()
        except Exception:
            logger.exception("[sandbox] 关闭后端失败")
    _backend = None
    _initialized = False
    _backend_name = "none"
