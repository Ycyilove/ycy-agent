"""lint 探测。"""
from __future__ import annotations
import logging
import os
import shutil
import subprocess
from typing import Any, Dict, Optional
from tools import tool

logger = logging.getLogger(__name__)


def _detect_lint(directory: str) -> Optional[str]:
    has_py = os.path.exists(os.path.join(directory, "pyproject.toml")) or os.path.exists(os.path.join(directory, "setup.py"))
    has_js = os.path.exists(os.path.join(directory, "package.json"))
    if has_py:
        if shutil.which("ruff"):
            return "ruff"
        if shutil.which("mypy"):
            return "mypy"
    if has_js and shutil.which("eslint"):
        return "eslint"
    for t in ("ruff", "eslint", "mypy"):
        if shutil.which(t):
            return t
    return None


@tool(
    name="lint",
    description="运行 lint（自动探测 ruff/eslint/mypy）。",
    parameters={
        "directory": {"type": "str", "description": "项目目录"},
        "path": {"type": "str", "description": "限定路径（可选）"},
        "tool": {"type": "str", "description": "auto/ruff/eslint/mypy，默认 auto"},
        "timeout": {"type": "int", "description": "超时秒数，默认 60"},
    },
    required=["directory"],
    category="verify",
    danger_level="safe",
)
def lint(directory: str, path: str = "", tool: str = "auto", timeout: int = 60) -> Dict[str, Any]:
    if not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    chosen = tool if tool != "auto" else _detect_lint(directory)
    if not chosen:
        return {"success": False, "error": "未找到 lint 工具（ruff/eslint/mypy 均未安装）"}
    target = path or "."
    cmd = {"ruff": ["ruff", "check", target], "eslint": ["eslint", target], "mypy": ["mypy", target]}.get(chosen)
    if not cmd:
        return {"success": False, "error": f"不支持的 lint 工具: {chosen}"}
    try:
        proc = subprocess.run(cmd, cwd=directory, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {"success": False, "error": f"{chosen} 未安装"}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"lint 超时（{timeout}s）"}
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    errors, warnings = [], []
    for line in out.splitlines():
        line = line.rstrip()
        if not line:
            continue
        if "error" in line.lower() or ": E" in line or line.startswith("E"):
            errors.append(line)
        elif "warning" in line.lower() or ": W" in line or line.startswith("W"):
            warnings.append(line)
    return {"success": proc.returncode == 0, "tool": chosen, "exit_code": proc.returncode, "errors": errors[:50], "warnings": warnings[:50], "stdout_tail": out[-3000:]}