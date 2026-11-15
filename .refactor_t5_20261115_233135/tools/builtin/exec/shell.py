"""run_shell: 白名单前缀 + 审批。双平台命令支持。"""
from __future__ import annotations

import logging
import os
import platform
import shlex
import shutil
import subprocess
import time
import uuid
from typing import Any, Dict, Optional

from tools import tool
from tools.builtin.fs.file import is_safe_path

logger = logging.getLogger(__name__)

_IS_WIN = platform.system() == "Windows"

_UNIX_PREFIXES = (
    "ls", "cat", "head", "tail", "wc", "grep", "find", "diff", "echo",
    "mkdir", "cp", "mv", "rm", "touch", "which",
    "pytest", "python -m", "python3 -m", "node", "npm", "pnpm", "yarn",
    "cargo", "go", "make", "cmake",
    "git status", "git diff", "git log", "git show", "git branch",
)
_WIN_PREFIXES = (
    "dir", "type", "findstr", "where",
    "mkdir", "copy", "move", "del", "echo",
    "pytest", "python -m", "python3 -m", "node", "npm", "pnpm", "yarn",
    "cargo", "go", "make", "cmake",
    "git status", "git diff", "git log", "git show", "git branch",
)
_BLOCKED_ALWAYS = {
    "curl", "wget", "nc", "ssh", "scp", "rsync",
    "sudo", "su", "chmod", "chown", "dd", "mkfs",
}
_SHELL_META = ("|", ">", "<", "&", ";", "$(", "`", "%")

_OUTPUT_DIR = os.path.join(os.getcwd(), "data", "tool_outputs")
_MAX_INLINE = 8000


def _check_command(command: str) -> Optional[str]:
    """返回 None 表示通过，否则返回拒绝原因。"""
    if not command or not isinstance(command, str):
        return "command 不能为空"
    cmd = command.strip()
    if any(m in cmd for m in _SHELL_META):
        return f"命令含 shell 元字符（{_SHELL_META}），不支持管道/重定向/变量展开，请分步执行"
    try:
        parts = shlex.split(cmd, posix=not _IS_WIN)
    except ValueError as e:
        return f"命令解析失败: {e}"
    if not parts:
        return "命令为空"
    first = parts[0].lower()
    if first in _BLOCKED_ALWAYS:
        return f"命令被拒绝: {first}"
    prefixes = _WIN_PREFIXES if _IS_WIN else _UNIX_PREFIXES
    for p in prefixes:
        pp = p.split()
        if parts[:len(pp)] == pp:
            return None
    return f"命令前缀不在白名单: {first}。允许: {', '.join(prefixes[:8])}..."


def _truncate(text: str, out_path: str) -> tuple[str, Optional[str]]:
    if len(text) <= _MAX_INLINE:
        return text, None
    os.makedirs(_OUTPUT_DIR, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    return text[:_MAX_INLINE] + f"\n... [truncated, full output: {out_path}]", out_path


@tool(
    name="run_shell",
    description=(
        "在工作目录执行单条 shell 命令（白名单前缀 + 审批）。"
        "不支持管道/重定向/变量展开。适用于 git、pytest、npm、cargo 等构建/测试命令。"
    ),
    parameters={
        "directory": {"type": "str", "description": "工作目录（必须在 workspace 内）"},
        "command": {"type": "str", "description": "命令，如 'git status' / 'pytest tests/'"},
        "timeout": {"type": "int", "description": "超时秒数，默认 60"},
        "env": {"type": "dict", "description": "额外环境变量（可选）"},
    },
    required=["directory", "command"],
    category="exec",
    danger_level="high",
    essential_when=("run", "shell"),
)
def run_shell(
    directory: str,
    command: str,
    timeout: int = 60,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """执行单条命令。"""
    if not directory or not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    abs_dir = os.path.abspath(directory)
    if not is_safe_path(abs_dir):
        return {"success": False, "error": f"路径受保护: {directory}"}

    reason = _check_command(command)
    if reason:
        return {"success": False, "error": reason}

    try:
        parts = shlex.split(command.strip(), posix=not _IS_WIN)
    except ValueError as e:
        return {"success": False, "error": f"命令解析失败: {e}"}

    run_env = os.environ.copy()
    if env and isinstance(env, dict):
        run_env.update({str(k): str(v) for k, v in env.items()})

    # Windows 下 echo/dir/type 等是 cmd 内建，不是可执行文件
    if _IS_WIN and parts and parts[0].lower() in ('echo', 'dir', 'type', 'copy', 'move', 'del', 'mkdir'):
        parts = ['cmd', '/c'] + parts

    start = time.time()
    try:
        proc = subprocess.run(
            parts,
            cwd=abs_dir,
            env=run_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "error": f"命令超时（{timeout}s）",
            "duration": round(time.time() - start, 3),
        }
    except FileNotFoundError as e:
        return {"success": False, "error": f"命令不存在: {e}"}
    except Exception as e:
        logger.exception("[run_shell] failed")
        return {"success": False, "error": f"执行失败: {e}"}

    duration = round(time.time() - start, 3)
    uid = uuid.uuid4().hex[:8]
    stdout_path = os.path.join(_OUTPUT_DIR, f"shell_{uid}_stdout.txt")
    stderr_path = os.path.join(_OUTPUT_DIR, f"shell_{uid}_stderr.txt")
    stdout, out_trunc = _truncate(proc.stdout or "", stdout_path)
    stderr, err_trunc = _truncate(proc.stderr or "", stderr_path)

    return {
        "success": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "duration": duration,
        "directory": abs_dir,
        "command": command.strip(),
        "stdout_output_path": out_trunc,
        "stderr_output_path": err_trunc,
    }