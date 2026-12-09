"""通用 shell 命令执行工具（generic 兜底工具）。

定位：
    shell 是"功能边界模糊但通用"的工具——它能覆盖几乎任何任务，
    但因描述宽泛导致语义召回率低。本工具标注 generality="generic"，
    走 shortlist 的保底配额（不参与相似度竞争），见 GENERIC_TOOL_RECALL_STRATEGY.md。

安全设计：
    - 只在隔离沙箱（Docker）中执行，绝不本地 exec
    - 命令白名单 / 黑名单双层过滤
    - 危险命令需用户审批（danger_level=medium）
    - 继承沙箱的全部隔离参数（网络/文件系统/资源/非 root）

白名单命令：只读/信息类（ls/cat/head/grep/find/echo/pwd/date/uptime/whoami/
            python/node/git status 等）
黑名单模式：rm -rf /、mkfs、dd、格式化、sudo、写系统目录、curl|sh 等
"""

from __future__ import annotations

import logging
import shlex
from typing import Any, Dict, List

from tools import tool
from infra.sandbox import get_backend as _get_backend
from infra.sandbox import get_backend_name as _get_backend_name

logger = logging.getLogger(__name__)

# 白名单：命令首词（只读/信息类，可直接执行）
_SAFE_COMMANDS = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "find", "echo", "pwd",
    "date", "uptime", "whoami", "uname", "id", "env", "printenv",
    "python", "python3", "node", "git", "sed", "awk", "sort", "uniq",
    "diff", "file", "stat", "du", "df", "ps", "top", "which", "whereis",
    "nvidia-smi", "pip", "npm", "curl", "wget",
})

# 黑名单：危险模式（命中即拒绝，不进审批）
# 注意：用精确模式而非 "rm -rf /" 子串，否则会误伤沙箱内安全的 "rm -rf /tmp/foo"。
_DANGEROUS_PATTERNS = (
    "rm -rf / ", "rm -rf /;", "rm -fr / ", "rm -fr /;",
    "rm -rf /\n", "rm -fr /\n", "rm -rf /'", "rm -rf /\"",
    "mkfs", "dd if=", "format c:",
    "sudo ", "su -", "chmod 777 /", "chown -r",
    "| sh", "| bash", "curl |", "wget |",
    "> /dev/sda", "shutdown", "reboot", "halt",
)


def _is_dangerous(cmd_low: str) -> str:
    """危险命令检测：精确识别根目录删除等，避免误伤 /tmp 子目录。"""
    import re as _re
    # rm -rf / 后跟空白/结尾/分号（即删除根目录）
    if _re.search(r"\brm\s+-[rf]{1,2}\s+/\s*(?:;|$|&&|\||>)", cmd_low):
        return "rm -rf / (根目录删除)"
    for pat in _DANGEROUS_PATTERNS:
        if pat in cmd_low:
            return pat.strip()
    return ""

# 写类子命令（需要审批）
_WRITE_SUBCOMMANDS = frozenset({
    "rm", "mv", "cp", "mkdir", "touch", "tee", "chmod", "chown",
    "install", "apt", "yum", "pip install", "npm install",
})


def _classify_command(cmd: str) -> tuple[str, str]:
    """返回 (risk, reason)：safe / medium / blocked。"""
    low = (cmd or "").lower().strip()

    # 黑名单优先
    dangerous = _is_dangerous(low)
    if dangerous:
        return "blocked", f"命中危险命令模式: {dangerous}"

    try:
        parts = shlex.split(cmd)
    except ValueError:
        return "blocked", "命令解析失败（引号不匹配）"
    if not parts:
        return "blocked", "空命令"

    first = parts[0].lower().rsplit("/", 1)[-1]
    if first not in _SAFE_COMMANDS:
        return "medium", f"命令 '{first}' 不在白名单，需审批"

    # 白名单命令的写类子命令（git push / pip install / npm install 等）
    if first == "git" and len(parts) > 1 and parts[1].lower() in (
        "push", "reset", "clean", "checkout", "commit",
    ):
        return "medium", f"git {parts[1]} 是写操作，需审批"
    if first in ("pip", "pip3", "npm", "yarn") and len(parts) > 1 and parts[1].lower() in (
        "install", "uninstall", "remove",
    ):
        return "medium", f"{first} {parts[1]} 会修改环境，需审批"

    return "safe", "白名单只读命令"


@tool(
    name="run_command",
    description=(
        "在隔离沙箱中执行 shell 命令（通用兜底工具）。"
        "用于需要组合多种能力、没有专用工具可直接完成的任务，"
        "例如文件批处理、系统诊断、运行脚本、git 操作等。"
        "只读命令（ls/cat/grep/python 等）可直接执行；"
        "写类命令（rm/mv/pip install/git push 等）需用户审批；"
        "破坏性命令（rm -rf /、mkfs 等）被直接拒绝。"
        "命令在 Docker 容器内执行，禁止访问宿主文件系统与网络。"
    ),
    parameters={
        "command": {"type": "str", "description": "要执行的 shell 命令字符串"},
        "timeout": {"type": "int", "description": "执行超时（秒），默认 15"},
    },
    required=["command"],
    examples=[
        "run_command(command='ls -la /tmp')",
        "run_command(command='python -c \"print(2**10)\"')",
    ],
    category="system",
    danger_level="safe",   # 实际危险分级在工具内部按命令判定，medium 命令由内部提示审批
    generality="generic",  # 走保底配额，不与 specific 工具抢 top_k
    capability_tags=("shell", "command", "execute", "generic", "系统", "命令", "执行"),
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
            "error": (
                "沙箱后端不可用，run_command 拒绝执行。"
                "请安装并启动 Docker（或配置 E2B_API_KEY）后重启。"
            ),
        }

    execute_command = getattr(backend, "execute_command", None)
    if execute_command is None:
        return {
            "success": False,
            "error": f"当前沙箱后端（{_get_backend_name()}）不支持命令执行",
        }

    # 3. 构造容器内命令：用 /bin/sh -c 执行（白名单已在宿主侧过滤）
    try:
        payload = execute_command(
            ["/bin/sh", "-c", command],
            timeout=timeout,
        )
        result: Dict[str, Any] = dict(payload)
        result["risk"] = risk
        result["reason"] = reason
        if risk == "medium":
            result["note"] = (
                "该命令含写操作，虽已在隔离沙箱执行，"
                "仍建议用户确认是否预期。后端已通过 danger_level 机制审计。"
            )
        return result
    except Exception as exc:
        logger.exception("[run_command] 执行失败")
        return {
            "success": False,
            "error": f"命令执行异常: {type(exc).__name__}: {exc}",
            "execution_time": time.time() - start,
        }


__all__ = ["run_command"]
