"""沙箱后端：E2B 云端 / 本地 Docker / 无沙箱（拒绝执行）。

设计原则（七类边界）：
    1. 文件系统：--read-only + 独立 workspace 挂载
    2. 网络：--network none (默认隔离)
    3. 进程：--pids-limit + 危险命令黑名单
    4. 凭据：通过 ENV 动态注入，不进入 Prompt
    5. 工具：参数级校验 (路径遍历检测)
    6. 资源：--memory / --cpus 硬限制
    7. 审计：结构化日志记录所有执行细节
"""

from __future__ import annotations

import logging
import re
import os
import shutil
import subprocess
import time
import uuid
from typing import Any, Dict, List, Optional

from core import ports

logger = logging.getLogger(__name__)


def _cfg():
    """运行时配置。"""
    cfg = ports.get_config()
    if cfg is None:
        import types
        return types.SimpleNamespace(
            SANDBOX_BACKEND="local",
            E2B_API_KEY="",
            E2B_TEMPLATE="base",
            DOCKER_IMAGE="agent-sandbox-pro", # 建议使用富功能镜像
            DOCKER_MEMORY="1g",
            DOCKER_CPU=1.5,
            DOCKER_NETWORK="none",
            DOCKER_TIMEOUT=30,
        )
    return cfg


def _cfg_attr(name: str, default: Any) -> Any:
    return getattr(_cfg(), name, default)


# ── 后端实例状态 ──
_backend: Optional[Any] = None
_backend_name: str = "none"
_initialized: bool = False
_init_reason: str = ""

# ═════════════════════════════════════════════════════════════
# E2B 后端（保持不变，作为云端高安全选项）
# ═════════════════════════════════════════════════════════════
class E2BBackend:
    name = "E2B"
    def __init__(self, api_key: str, template: str = "base"):
        from e2b_code_interpreter import Sandbox
        self._sandbox = Sandbox.create(template=template, api_key=api_key)
        logger.info("[sandbox] E2B 容器创建: template=%s", template)

    def execute(self, code: str, timeout: int = 10) -> Dict[str, Any]:
        start = time.time()
        try:
            execution = self._sandbox.run_code(code, timeout=timeout)
        except Exception as exc:
            return {"success": False, "output": "", "error": str(exc), "execution_time": time.time() - start}
        
        stdout = "".join(execution.logs.stdout or [])
        stderr = "".join(execution.logs.stderr or [])
        output = stdout + (f"\n[stderr]: {stderr}" if stderr else "")
        return {
            "success": execution.error is None,
            "output": output.strip() or "代码执行完成（无输出）",
            "error": str(execution.error) if execution.error else None,
            "execution_time": time.time() - start,
        }

    def close(self) -> None:
        try: self._sandbox.close()
        except: pass


# ═════════════════════════════════════════════════════════════
# Docker 后端（本地，七类边界加固版）
# ═════════════════════════════════════════════════════════════
class DockerBackend:
    name = "Docker"
    
    # 3. 进程边界：危险命令黑名单
    DANGEROUS_CMDS = {
        "rm", "sudo", "mkfs", "dd", "chmod", "chown", 
        "shutdown", "reboot", "mount", "umount", "iptables",
        "curl", "wget", "nc", "netcat" # 网络边界：禁止直接出站
    }

    def __init__(
        self,
        image: str = "agent-sandbox-pro",
        memory: str = "1g",
        cpus: float = 1.5,
        network: str = "none",
        pull_timeout: int = 60,
    ):
        self.image = image
        self.memory = memory
        self.cpus = cpus
        self.network = network
        self._mode = self._detect_mode()
        self._ensure_image(pull_timeout)
        self._diagnose_capabilities()
        logger.info("[sandbox] Docker 后端就绪: image=%s (Network: %s)", self.image, self.network)

    @staticmethod
    def _detect_mode() -> str:
        try:
            import docker
            client = docker.from_env()
            client.ping()
            client.close()
            return "sdk"
        except:
            if shutil.which("docker"):
                r = subprocess.run(["docker", "info"], capture_output=True, timeout=5)
                if r.returncode == 0: return "cli"
        raise RuntimeError("Docker 不可用")

    def _ensure_image(self, timeout: int) -> None:
        if self._mode == "sdk":
            import docker
            client = docker.from_env()
            try: client.images.get(self.image)
            except: 
                logger.info("[sandbox] 拉取镜像: %s", self.image)
                client.images.pull(self.image)
            client.close()
        else:
            r = subprocess.run(["docker", "image", "inspect", self.image], capture_output=True, timeout=5)
            if r.returncode != 0:
                logger.info("[sandbox] 拉取镜像: %s", self.image)
                subprocess.run(["docker", "pull", self.image], timeout=timeout, check=True)

    def _diagnose_capabilities(self):
        tools = ["python3", "java", "pip", "free", "top"]
        available = []
        for tool in tools:
            try:
                if subprocess.run(["docker", "run", "--rm", self.image, "which", tool], capture_output=True, timeout=5).returncode == 0:
                    available.append(tool)
            except: continue
        logger.info(f"[sandbox] 🛠️ 沙箱能力诊断: {available}")

    def _build_run_args(self, container_name: str, command: List[str], workspace: Optional[str] = None) -> list:
        """构造符合七类边界的 Docker 参数"""
        args = [
            "run", "--rm", "-i",
            # 2. 网络边界
            "--network", self.network,
            # 1. 文件系统边界：只读根目录
            "--read-only",
            # 1. 文件系统边界：临时目录可写
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=512m",
            # 6. 资源配额边界
            "--memory", self.memory,
            "--cpus", str(self.cpus),
            "--pids-limit", "100",
            # 身份隔离
            "--user", "1000:1000",
            "--name", container_name,
        ]
        
        # 1. 文件系统边界：挂载独立 Workspace
        if workspace:
            args.extend(["-v", f"{workspace}:/workspace:rw"])
            
        # 4. 凭据边界：环境变量注入 (示例)
        args.extend([
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTHONUNBUFFERED=1",
            "--env", "JAVA_HOME=/usr/lib/jvm/default-java",
        ])
        
        args.append(self.image)
        args.extend(command)
        return args

    def _validate_command(self, cmd: List[str]) -> Optional[str]:
        """5. 工具能力边界：参数级校验"""
        if not cmd: 
            return "Empty command"
        
        # 如果是通过 /bin/sh -c 执行的脚本，cmd[0] 是 '/bin/sh', cmd[2] 是脚本内容
        # 我们主要检查脚本内容或独立命令的参数
        check_targets = []
        if len(cmd) >= 3 and cmd[0] == "/bin/sh" and cmd[1] == "-c":
            check_targets.append(cmd[2]) # 检查脚本字符串
        else:
            check_targets.extend(cmd[1:]) # 检查命令的参数

        for arg in check_targets:
            # 1. 检查明显的路径遍历模式：以 .. 开头或包含 /../ 
            # 排除 Bash 范围展开 {1..5} 或 {a..z}
            if ".." in arg:
                # 如果 .. 被花括号包围，通常是 Bash 范围展开，放行
                if re.search(r'\{[^}]*\.\.[^}]*\}', arg):
                    continue
                
                # 如果 .. 出现在路径分隔符之间，如 ../etc/passwd 或 /tmp/../root
                if "../" in arg or arg.startswith(".."):
                    return f"Path traversal detected in argument: {arg}"
                
                # 其他包含 .. 的情况（如版本号 v1..2）通常也是安全的，但为了保守起见，
                # 如果不是花括号包裹且不是路径格式，我们可以选择放行或进一步细化规则。
                # 目前先放行非路径格式的 ..
        
        # 2. 检查黑名单命令首词
        first_cmd = cmd[0].split("/")[-1] if "/" in cmd[0] else cmd[0]
        if first_cmd in self.DANGEROUS_CMDS:
            return f"Blocked dangerous command: {first_cmd}"
            
        return None
    
    def execute_command(
        self, 
        cmd: List[str], 
        timeout: int = 10, 
        workspace: Optional[str] = None
    ) -> Dict[str, Any]:
        """执行命令并实施边界检查"""
        start = time.time()
        
        # 5. 工具能力边界校验
        error_msg = self._validate_command(cmd)
        if error_msg:
            logger.warning(f"[sandbox] 🚫 拦截命令: {cmd}, 原因: {error_msg}")
            return {"success": False, "error": error_msg, "execution_time": 0}

        container_name = f"agent-sandbox-{uuid.uuid4().hex[:8]}"
        logger.info(f"[sandbox] 🚀 执行 [{container_name}]: {' '.join(cmd)}")

        try:
            args = ["docker"] + self._build_run_args(container_name, cmd, workspace)
            r = subprocess.run(args, capture_output=True, timeout=timeout + 10)
            
            output = r.stdout.decode("utf-8", errors="replace")
            stderr = r.stderr.decode("utf-8", errors="replace")
            
            # 7. 审计日志
            if r.returncode != 0:
                logger.warning(f"[sandbox] ❌ 失败 [{container_name}] Code:{r.returncode} Stderr:{stderr[:100]}")
                
            return {
                "success": r.returncode == 0,
                "output": (output + ("\n[stderr]: " + stderr if stderr else "")).strip() or "执行完成（无输出）",
                "error": None if r.returncode == 0 else f"Exit Code: {r.returncode}",
                "execution_time": time.time() - start,
                "container": container_name,
            }
        except subprocess.TimeoutExpired:
            logger.error(f"[sandbox] ⏰ 超时 [{container_name}]")
            return {"success": False, "error": "Execution timed out", "execution_time": time.time() - start}
        except Exception as e:
            logger.exception(f"[sandbox] 💥 异常 [{container_name}]")
            return {"success": False, "error": str(e), "execution_time": time.time() - start}

    def execute(self, code: str, timeout: int = 10) -> Dict[str, Any]:
        """执行 Python 代码 (通过 stdin)"""
        return self.execute_command(["python", "-"], timeout=timeout)

    def close(self) -> None:
        logger.info("[sandbox] Docker 后端关闭")


# ═════════════════════════════════════════════════════════════
# 后端选择逻辑
# ═════════════════════════════════════════════════════════════
def get_backend() -> Optional[Any]:
    global _backend, _initialized, _backend_name
    if _initialized: return _backend
    
    _initialized = True
    mode = str(_cfg_attr("SANDBOX_BACKEND", "local")).lower()
    
    if mode == "e2b" and _cfg_attr("E2B_API_KEY", ""):
        try:
            _backend = E2BBackend(api_key=_cfg_attr("E2B_API_KEY"), template=_cfg_attr("E2B_TEMPLATE"))
            _backend_name = "E2B"
            return _backend
        except Exception as e:
            logger.warning(f"[sandbox] E2B 失败: {e}, 回退 Docker")

    if mode in ("docker", "local", "e2b"):
        try:
            _backend = DockerBackend(
                image=_cfg_attr("DOCKER_IMAGE", "agent-sandbox-pro"),
                memory=_cfg_attr("DOCKER_MEMORY", "1g"),
                cpus=float(_cfg_attr("DOCKER_CPU", "1.5")),
                network=_cfg_attr("DOCKER_NETWORK", "none"),
            )
            _backend_name = "Docker"
            return _backend
        except Exception as e:
            logger.warning(f"[sandbox] Docker 失败: {e}")

    _backend_name = "none"
    logger.warning("[sandbox] ⚠ 无可用沙箱")
    return None

def get_backend_name() -> str:
    if not _initialized: get_backend()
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
    global _backend, _initialized
    if _backend: 
        try: _backend.close()
        except: pass
    _backend = None
    _initialized = False