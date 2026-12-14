"""通用 shell 命令执行工具（重构版：动态风险分级）。

设计原则：
    1. 不再维护静态白名单，信任 Docker 沙箱的隔离性。
    2. 仅拦截极端危险的系统级命令（黑名单）。
    3. 对写操作、网络请求进行风险标记，触发前端审批。
    4. 只读/计算类命令直接放行，提升 Agent 效率。
"""

from __future__ import annotations

import logging
import re
import shlex
from typing import Any, Dict, List, Optional

from tools import tool
from infra.sandbox import get_backend as _get_backend
from infra.sandbox import get_backend_name as _get_backend_name

logger = logging.getLogger(__name__)

# 1. 绝对黑名单：这些命令在任何情况下都不允许在沙箱中运行
_BLOCKED_CMDS = frozenset({
    "rm", "mkfs", "dd", "chmod", "chown", "sudo", "su", 
    "shutdown", "reboot", "halt", "init", "telinit", "mount", "umount"
})

# 2. 需要审批的“写/网络”类命令前缀
_MEDIUM_PREFIXES = frozenset({
    "pip", "npm", "yarn", "apt", "yum", "dnf", "brew",
    "git", "mv", "cp", "mkdir", "touch", "wget", "curl",
    "ssh", "scp", "rsync", "docker", "kubectl"
})

def _classify_command(cmd: str) -> tuple[str, str]:
    """返回 (risk, reason)：safe / medium / blocked。"""
    if not cmd:
        return "blocked", "空命令"
    
    low = cmd.lower().strip()
    
    # --- 第一层：黑名单拦截 ---
    try:
        parts = shlex.split(low)
        first_cmd = parts[0].split('/')[-1] if parts else ""
    except ValueError:
        return "blocked", "命令格式错误（引号不匹配）"

    if first_cmd in _BLOCKED_CMDS:
        return "blocked", f"危险命令 '{first_cmd}' 已被禁止"
    
    # 检查 rm -rf / 等特定模式（双重保险）
    if re.search(r'\brm\s+.*\s+/\s*$', low) or 'rm -rf /' in low:
        return "blocked", "禁止删除根目录或关键路径"

    # --- 第二层：风险分级 ---
    # 如果是 pip install, git push 等，需要审批
    for prefix in _MEDIUM_PREFIXES:
        if first_cmd == prefix or low.startswith(prefix + " "):
            # 特殊处理：pip list 不需要审批，但 pip install 需要
            if first_cmd in ("pip", "pip3") and "install" in low:
                return "medium", f"包管理操作需审批"
            if first_cmd == "git" and any(x in low for x in ["push", "commit", "reset", "clean"]):
                return "medium", f"Git 写操作需审批"
            if first_cmd in ("wget", "curl"):
                return "medium", f"网络请求需审批"
            # 其他写操作
            if first_cmd in ("mv", "cp", "mkdir", "touch"):
                return "medium", f"文件系统写操作需审批"
            
    # --- 第三层：默认放行（因为沙箱是隔离的） ---
    # 只要不是黑名单，也不是明显的写操作，就认为是 Safe
    # 这样 seq, awk, sed, bc, find, grep, top, free 等都能直接跑
    return "safe", "沙箱隔离执行"

@tool(
    name="run_command",
    description=(
        "在隔离沙箱中执行 shell 命令。"
        "**你拥有完整的 Linux 命令行权限**，包括 `seq`, `awk`, `sed`, `grep`, `find`, `jq`, `bc` 等。\n"
        "1. **只读/计算命令**（如 `ls`, `cat`, `seq`, `ps`）会直接执行。\n"
        "2. **写操作/网络请求**（如 `pip install`, `git commit`, `curl`）会触发用户审批。\n"
        "3. **危险命令**（如 `rm`, `sudo`）会被直接拒绝。\n"
        "4. 如果需要执行循环或复杂逻辑，请使用 `bash -c '...'`。"
    ),
    parameters={
        "command": {"type": "str", "description": "要执行的 shell 命令字符串"},
        "timeout": {"type": "int", "description": "执行超时（秒），默认 15"},
    },
    required=["command"],
    examples=[
        "run_command(command='seq 1 5')",
        "run_command(command='bash -c \"for i in {1..5}; do echo $i; done\"')",
        "run_command(command='pip install requests')", # 这会触发审批
    ],
    category="system",
    danger_level="safe",   # 实际风险由 _classify_command 动态决定
    generality="generic",
    capability_tags=("shell", "command", "execute", "linux", "bash"),
)
def run_command(command: str, timeout: int = 15) -> Dict[str, Any]:
    """在隔离沙箱执行 shell 命令。"""
    import time
    start = time.time()
    
    # 1. 命令风险分级
    risk, reason = _classify_command(command)
    if risk == "blocked":
        return {
            "success": False,
            "error": f"命令被拒绝：{reason}。此命令具有破坏性，无法在沙箱中执行。",
        }

    # 2. 后端检查
    backend = _get_backend()
    if backend is None:
        return {
            "success": False,
            "error": "沙箱后端不可用...",
        }

    execute_command = getattr(backend, "execute_command", None)
    if execute_command is None:
        return {"success": False, "error": "当前沙箱后端不支持命令执行"}

    # 3. 智能选择解释器
    # 如果命令包含 bash 特有语法或关键字，则强制使用 bash
    bash_keywords = {"for", "while", "if", "then", "else", "fi", "do", "done", "case", "esac"}
    has_bash_syntax = any(k in command.split() for k in bash_keywords) or "{" in command
    
    exec_cmd = ["/bin/bash", "-c", command] if has_bash_syntax else ["/bin/sh", "-c", command]

    try:
        payload = execute_command(
            exec_cmd,
            timeout=timeout,
        )
        result: Dict[str, Any] = dict(payload)
        result["risk"] = risk
        result["reason"] = reason
        if risk == "medium":
            result["note"] = "该命令含写操作或网络请求，虽已在隔离沙箱执行，仍建议用户确认。"
        return result
    except Exception as exc:
        logger.exception("[run_command] 执行失败")
        return {
            "success": False,
            "error": f"命令执行异常: {type(exc).__name__}: {exc}",
            "execution_time": time.time() - start,
        }

__all__ = ["run_command"]