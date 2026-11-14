"""apply_patch: 原子多 hunk 编辑。"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from tools import tool
from tools.builtin.fs.file import is_safe_path

logger = logging.getLogger(__name__)


@tool(
    name="apply_patch",
    description=(
        "原子多 hunk 编辑。每个 hunk 的 old 必须在文件里唯一匹配；"
        "atomic=True 时任一失败整体不写。适合大文件多段修改。"
    ),
    parameters={
        "file_path": {"type": "str", "description": "目标文件"},
        "hunks": {"type": "list", "description": "[{old, new}] 列表"},
        "atomic": {"type": "bool", "description": "默认 True（全成功才写）"},
        "encoding": {"type": "str", "description": "默认 utf-8"},
    },
    required=["file_path", "hunks"],
    category="file",
    danger_level="medium",
)
def apply_patch(
    file_path: str,
    hunks: List[Dict[str, str]],
    atomic: bool = True,
    encoding: str = "utf-8",
) -> Dict[str, Any]:
    """多 hunk 替换。"""
    if not os.path.isfile(file_path):
        return {"success": False, "error": f"文件不存在: {file_path}"}
    if not is_safe_path(os.path.abspath(file_path)):
        return {"success": False, "error": "路径受保护"}
    if not hunks:
        return {"success": False, "error": "hunks 为空"}

    try:
        with open(file_path, "r", encoding=encoding) as f:
            content = f.read()
    except Exception as e:
        return {"success": False, "error": f"读取失败: {e}"}

    old_size = len(content)
    # 校验每个 hunk
    line_numbers: List[Optional[int]] = []
    for i, h in enumerate(hunks):
        if not isinstance(h, dict):
            return {"success": False, "failed_hunk": i, "error": "hunk 必须是 {old, new}"}
        old = h.get("old", "")
        if not old:
            return {"success": False, "failed_hunk": i, "error": "hunk.old 为空"}
        count = content.count(old)
        if count == 0:
            return {"success": False, "failed_hunk": i, "error": f"hunk[{i}].old 未匹配"}
        if count > 1:
            return {"success": False, "failed_hunk": i, "error": f"hunk[{i}].old 出现 {count} 次，不唯一"}
        line_numbers.append(content[: content.index(old)].count("\n") + 1)

    # 应用（每个 old 已唯一，replace 1 次）
    new_content = content
    applied = 0
    for i, h in enumerate(hunks):
        old = h["old"]
        new = h.get("new", "")
        if old not in new_content:
            if atomic:
                return {"success": False, "failed_hunk": i, "error": f"hunk[{i}] 在应用阶段失配（前置 hunk 影响）"}
            continue
        new_content = new_content.replace(old, new, 1)
        applied += 1

    if not atomic and applied == 0:
        return {"success": False, "error": "无 hunk 应用"}

    if atomic and applied != len(hunks):
        return {"success": False, "error": f"仅应用 {applied}/{len(hunks)}"}

    try:
        with open(file_path, "w", encoding=encoding) as f:
            f.write(new_content)
    except Exception as e:
        return {"success": False, "error": f"写入失败: {e}"}

    return {
        "success": True,
        "file_path": os.path.abspath(file_path),
        "applied": applied,
        "line_numbers": line_numbers,
        "old_size": old_size,
        "new_size": len(new_content),
    }