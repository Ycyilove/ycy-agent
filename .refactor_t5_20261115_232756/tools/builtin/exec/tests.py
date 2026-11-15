"""run_tests: pytest/npm/cargo/go，framework=auto 探测。"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

from tools import tool
from tools.builtin.fs.file import is_safe_path

logger = logging.getLogger(__name__)

_FAIL_LINE = re.compile(r"^(FAILED|ERROR)\s+(\S+)(?:\s+-\s+(.+))?$", re.M)
_PASS_SUMMARY = re.compile(r"(\d+)\s+passed", re.I)
_FAIL_SUMMARY = re.compile(r"(\d+)\s+failed", re.I)


def _detect_framework(directory: str) -> str:
    """按文件探测框架。"""
    if os.path.exists(os.path.join(directory, "pyproject.toml")) or \
       os.path.exists(os.path.join(directory, "pytest.ini")) or \
       os.path.exists(os.path.join(directory, "setup.cfg")) or \
       os.path.exists(os.path.join(directory, "tox.ini")):
        return "pytest"
    pkg = os.path.join(directory, "package.json")
    if os.path.exists(pkg):
        try:
            with open(pkg, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "test" in (data.get("scripts") or {}):
                return "npm"
        except Exception:
            pass
    if os.path.exists(os.path.join(directory, "Cargo.toml")):
        return "cargo"
    if os.path.exists(os.path.join(directory, "go.mod")):
        return "go"
    # 默认 pytest
    return "pytest"


def _build_cmd(framework: str, test_path: str) -> List[str]:
    if framework == "pytest":
        return [sys.executable, "-m", "pytest", test_path, "-q", "--no-header", "--tb=short"]
    if framework == "npm":
        return ["npm", "test", "--", "--run"]
    if framework == "cargo":
        return ["cargo", "test"]
    if framework == "go":
        return ["go", "test", "./..."]
    raise ValueError(f"未知 framework: {framework}")


@tool(
    name="run_tests",
    description=(
        "运行项目测试。framework=auto 按 pyproject.toml/package.json/Cargo.toml/go.mod 探测。"
        "返回退出码、通过/失败数量、失败用例。"
    ),
    parameters={
        "directory": {"type": "str", "description": "项目根目录（必须在 workspace 内）"},
        "framework": {"type": "str", "description": "auto/pytest/npm/cargo/go，默认 auto"},
        "test_path": {"type": "str", "description": "测试路径，默认 tests/"},
        "timeout": {"type": "int", "description": "超时秒数，默认 120"},
    },
    required=["directory"],
    category="code",
    danger_level="medium",
)
def run_tests(
    directory: str,
    framework: str = "auto",
    test_path: str = "tests/",
    timeout: int = 120,
) -> Dict[str, Any]:
    """运行测试。"""
    if not os.path.isdir(directory):
        return {"success": False, "error": f"目录不存在: {directory}"}
    abs_dir = os.path.abspath(directory)
    if not is_safe_path(abs_dir):
        return {"success": False, "error": "路径受保护"}

    if framework == "auto":
        framework = _detect_framework(abs_dir)
    if framework not in ("pytest", "npm", "cargo", "go"):
        return {"success": False, "error": f"不支持的 framework: {framework}"}

    cmd = _build_cmd(framework, test_path)
    try:
        proc = subprocess.run(
            cmd,
            cwd=abs_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {
            "success": False, "framework": framework, "exit_code": -1,
            "passed": 0, "failed": 0, "failures": [], "stdout_tail": "",
            "message": f"{framework} 超时（{timeout}s）",
        }
    except FileNotFoundError as e:
        return {
            "success": False, "framework": framework, "exit_code": -1,
            "error": f"命令不存在: {e}",
        }
    except Exception as e:
        logger.exception("[run_tests] failed")
        return {
            "success": False, "framework": framework, "exit_code": -1,
            "error": f"执行失败: {e}",
        }

    stdout = (proc.stdout or "") + "\n" + (proc.stderr or "")
    exit_code = proc.returncode
    passed = failed = 0
    failures: List[Dict[str, str]] = []

    if framework == "pytest":
        m = _PASS_SUMMARY.search(stdout)
        if m: passed = int(m.group(1))
        m = _FAIL_SUMMARY.search(stdout)
        if m: failed = int(m.group(1))
        for fm in _FAIL_LINE.finditer(stdout):
            failures.append({"test": fm.group(2), "message": (fm.group(3) or "").strip()})

    return {
        "success": exit_code == 0,
        "framework": framework,
        "exit_code": exit_code,
        "passed": passed,
        "failed": failed,
        "failures": failures[:20],
        "stdout_tail": stdout[-3000:],
        "message": f"{framework} {'通过' if exit_code == 0 else '失败'} (exit={exit_code})",
    }