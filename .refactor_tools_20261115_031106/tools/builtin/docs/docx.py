from ._common import _check_path, _human_size
"""二进制文档处理工具（PDF / XLSX / DOCX）。

设计：
    - 读类工具 danger_level=safe，写类=medium
    - 复用 file.py 的 is_safe_path 路径保护
    - 不依赖 pandas：Excel 用 openpyxl，PDF 用 pypdf，DOCX 用 python-docx
    - 所有写操作返回 new_path，方便 orchestrator 记录 file_log
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import tool


logger = logging.getLogger(__name__)


# ── 复用 file.py 的路径保护 ──
try:
    from .file import is_safe_path
except ImportError:
    def is_safe_path(path: str, base_dir: str = None) -> bool:  # type: ignore
        return True


# ═════════════════════════════════════════════════════════════
# PDF
# ═════════════════════════════════════════════════════════════



@tool(
    name="edit_docx",
    description="在 Word 文档里做查找替换。",
    parameters={
        "file_path": {"type": "str", "description": "Word 路径（必填）"},
        "find": {"type": "str", "description": "要查找的文本（必填）"},
        "replace": {"type": "str", "description": "替换为（必填）"},
    },
    required=["file_path", "find", "replace"],
    examples=[
        "edit_docx(file_path='a.docx', find='旧', replace='新')",
    ],
    category="document",
    danger_level="medium",
)
def edit_docx(file_path: str, find: str, replace: str) -> Dict[str, Any]:
    """编辑 Word（查找替换）。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from docx import Document
    except ImportError:
        return {"success": False, "error": "需要安装 python-docx"}

    try:
        doc = Document(file_path)
        replaced_count = 0

        for para in doc.paragraphs:
            for run in para.runs:
                if find in run.text:
                    run.text = run.text.replace(find, replace)
                    replaced_count += 1

        # 表格内也替换
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        for run in para.runs:
                            if find in run.text:
                                run.text = run.text.replace(find, replace)
                                replaced_count += 1

        doc.save(file_path)

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "replaced_count": replaced_count,
            "message": (
                f"已替换 {replaced_count} 处"
                if replaced_count
                else "未找到匹配文本"
            ),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}

@tool(
    name="read_docx_text",
    description="读取 Word 文档（.docx）的段落文本。",
    parameters={
        "file_path": {"type": "str", "description": "Word 路径（必填）"},
        "max_chars": {"type": "int", "description": "最大字符数，默认 50000"},
    },
    required=["file_path"],
    examples=["read_docx_text(file_path='D:/a/report.docx')"],
    category="document",
    danger_level="safe",
    essential_when=("read", "document")
)
def read_docx_text(file_path: str, max_chars: int = 50000) -> Dict[str, Any]:
    """读 Word 文本。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from docx import Document
    except ImportError:
        return {"success": False, "error": "需要安装 python-docx"}

    try:
        doc = Document(file_path)
        paragraphs = [p.text for p in doc.paragraphs]
        content = "\n".join(paragraphs)
        truncated = len(content) > max_chars

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "paragraph_count": len(paragraphs),
            "table_count": len(doc.tables),
            "content": content[:max_chars],
            "char_count": len(content),
            "truncated": truncated,
            "message": f"读取 {len(paragraphs)} 段落、{len(doc.tables)} 表格",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}



@tool(
    name="read_docx_tables",
    description="读取 Word 文档里的所有表格（返回二维数组）。",
    parameters={
        "file_path": {"type": "str", "description": "Word 路径（必填）"},
    },
    required=["file_path"],
    examples=["read_docx_tables(file_path='D:/a/report.docx')"],
    category="document",
    danger_level="safe",
)
def read_docx_tables(file_path: str) -> Dict[str, Any]:
    """读 Word 表格。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from docx import Document
    except ImportError:
        return {"success": False, "error": "需要安装 python-docx"}

    try:
        doc = Document(file_path)
        tables = []
        for ti, table in enumerate(doc.tables):
            rows = []
            for row in table.rows:
                rows.append([cell.text for cell in row.cells])
            tables.append({"index": ti, "rows": rows, "row_count": len(rows)})

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "table_count": len(tables),
            "tables": tables,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}



@tool(
    name="write_docx",
    description="从段落列表生成 Word 文档（.docx）。",
    parameters={
        "paragraphs": {"type": "list", "description": "段落列表（字符串列表）"},
        "file_path": {"type": "str", "description": "输出路径（必填）"},
        "title": {"type": "str", "description": "文档标题（可选）"},
    },
    required=["paragraphs", "file_path"],
    examples=[
        "write_docx(paragraphs=['第一段', '第二段'], file_path='out.docx', title='报告')",
    ],
    category="document",
    danger_level="medium",
    essential_when=("generate", "document"),
)
def write_docx(
    paragraphs: List[str],
    file_path: str,
    title: str = None,
) -> Dict[str, Any]:
    """写 Word。"""
    if not is_safe_path(os.path.abspath(file_path)):
        return {"success": False, "error": "路径受保护"}

    try:
        from docx import Document
    except ImportError:
        return {"success": False, "error": "需要安装 python-docx"}

    try:
        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        doc = Document()

        if title:
            doc.add_heading(title, level=1)

        for para in paragraphs:
            doc.add_paragraph(para)

        doc.save(file_path)

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "paragraph_count": len(paragraphs),
            "has_title": bool(title),
            "message": f"已写入 {len(paragraphs)} 段落到 {file_path}",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}



