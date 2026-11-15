"""git 只读 + commit。"""
from __future__ import annotations
import logging
import os
import subprocess
from typing import Any, Dict, List
from tools import tool

logger = logging.getLogger(__name__)


def _run_git(directory: str, args: List[str], timeout: int = 30) -> Dict[str, Any]:
    try:
        proc = subprocess.run(["git"] + args, cwd=directory, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"success": proc.returncode == 0, "exit_code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except FileNotFoundError:
        return {"success": False, "error": "git 未安装"}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"git 超时（{timeout}s）"}
    except Exception as e:
        return {"success": False, "error": f"git 执行失败: {e}"}


@tool(
    name="git_status",
    description="查看 git 状态。",
    parameters={"directory": {"type": "str", "description": "仓库目录"}},
    required=["directory"],
    category="verify",
    danger_level="safe",
)
def git_status(directory: str) -> Dict[str, Any]:
    if not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    r = _run_git(directory, ["status", "--porcelain=v1", "-b"])
    if not r.get("success") and r.get("error"):
        return r
    branch = ""
    staged, unstaged, untracked = [], [], []
    for line in (r.get("stdout") or "").splitlines():
        if line.startswith("## "):
            branch = line[3:].split("...")[0].strip()
            continue
        if len(line) < 3:
            continue
        x, y, path = line[0], line[1], line[3:].strip()
        if x == "?" and y == "?":
            untracked.append(path)
        elif x != " " and x != "?":
            staged.append(path)
        elif y != " ":
            unstaged.append(path)
    return {"success": True, "branch": branch, "staged": staged, "unstaged": unstaged, "untracked": untracked, "count": len(staged) + len(unstaged) + len(untracked)}


@tool(
    name="git_diff",
    description="查看 git diff。",
    parameters={
        "directory": {"type": "str", "description": "仓库目录"},
        "file_path": {"type": "str", "description": "限定文件（可选）"},
        "staged": {"type": "bool", "description": "看暂存区，默认 False"},
    },
    required=["directory"],
    category="verify",
    danger_level="safe",
)
def git_diff(directory: str, file_path: str = "", staged: bool = False) -> Dict[str, Any]:
    if not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    args = ["diff", "--no-color"]
    if staged:
        args.append("--cached")
    if file_path:
        args.extend(["--", file_path])
    r = _run_git(directory, args)
    if not r.get("success") and r.get("error"):
        return r
    diff = r.get("stdout") or ""
    files = set()
    for line in diff.splitlines():
        if line.startswith("+++ b/") or line.startswith("--- a/"):
            files.add(line[6:].strip())
    return {"success": True, "diff": diff, "files_changed": len(files), "staged": staged}


@tool(
    name="git_commit",
    description="git add -A && git commit -m。danger=high，需审批。",
    parameters={
        "directory": {"type": "str", "description": "仓库目录"},
        "message": {"type": "str", "description": "commit message"},
    },
    required=["directory", "message"],
    category="verify",
    danger_level="high",
)
def git_commit(directory: str, message: str) -> Dict[str, Any]:
    from tools.builtin.fs.file import is_safe_path
    if not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    if not is_safe_path(os.path.abspath(directory)):
        return {"success": False, "error": "路径受保护"}
    if not message or not message.strip():
        return {"success": False, "error": "message 为空"}
    add = _run_git(directory, ["add", "-A"])
    if not add.get("success"):
        return {"success": False, "error": f"git add 失败: {add.get('stderr') or add.get('error')}"}
    commit = _run_git(directory, ["commit", "-m", message])
    if not commit.get("success"):
        return {"success": False, "error": f"git commit 失败: {commit.get('stderr') or commit.get('error')}"}
    head = _run_git(directory, ["rev-parse", "HEAD"])
    return {"success": True, "commit_hash": (head.get("stdout") or "").strip() if head.get("success") else "", "message": message}