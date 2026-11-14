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
    name="read_pdf_metadata",
    description="读取 PDF 元数据（页数、标题、作者、创建时间）。",
    parameters={
        "file_path": {"type": "str", "description": "PDF 文件路径（必填）"},
    },
    required=["file_path"],
    examples=["read_pdf_metadata(file_path='D:/a/paper.pdf')"],
    category="document",
    danger_level="safe",
)
def read_pdf_metadata(file_path: str) -> Dict[str, Any]:
    """读取 PDF 元数据。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from pypdf import PdfReader
    except ImportError:
        return {"success": False, "error": "需要安装 pypdf"}

    try:
        reader = PdfReader(file_path)
        meta = reader.metadata or {}
        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "total_pages": len(reader.pages),
            "title": meta.get("/Title"),
            "author": meta.get("/Author"),
            "subject": meta.get("/Subject"),
            "creator": meta.get("/Creator"),
            "producer": meta.get("/Producer"),
            "encrypted": reader.is_encrypted,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}



@tool(
    name="merge_pdfs",
    description="合并多个 PDF 为一个文件。",
    parameters={
        "pdf_paths": {"type": "list", "description": "PDF 路径列表（按顺序合并）"},
        "output_path": {"type": "str", "description": "输出路径（必填）"},
    },
    required=["pdf_paths", "output_path"],
    examples=[
        "merge_pdfs(pdf_paths=['a.pdf', 'b.pdf'], output_path='merged.pdf')",
    ],
    category="document",
    danger_level="medium",
)
def merge_pdfs(pdf_paths: List[str], output_path: str) -> Dict[str, Any]:
    """合并 PDF。"""
    if not pdf_paths or len(pdf_paths) < 2:
        return {"success": False, "error": "至少需要 2 个 PDF 文件"}

    for p in pdf_paths:
        err = _check_path(p)
        if err:
            return err

    if not is_safe_path(os.path.abspath(output_path)):
        return {"success": False, "error": "输出路径受保护"}

    try:
        from pypdf import PdfWriter, PdfReader
    except ImportError:
        return {"success": False, "error": "需要安装 pypdf"}

    try:
        writer = PdfWriter()
        total_pages = 0
        for p in pdf_paths:
            reader = PdfReader(p)
            for page in reader.pages:
                writer.add_page(page)
                total_pages += 1

        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        with open(output_path, "wb") as f:
            writer.write(f)

        return {
            "success": True,
            "output_path": os.path.abspath(output_path),
            "source_count": len(pdf_paths),
            "total_pages": total_pages,
            "message": f"已合并 {len(pdf_paths)} 个 PDF，共 {total_pages} 页 → {output_path}",
        }
    except Exception as e:
        return {"success": False, "error": f"合并失败: {e}"}



@tool(
    name="read_pdf_text",
    description=(
        "读取 PDF 文件的文本内容，支持指定页码范围。"
        "用于「这个 PDF 讲了什么」「提取第 3-5 页内容」这类问题。"
    ),
    parameters={
        "file_path": {"type": "str", "description": "PDF 文件路径（必填）"},
        "start_page": {"type": "int", "description": "起始页码（从 1 开始），默认 1"},
        "end_page": {"type": "int", "description": "结束页码（含），默认读全部"},
        "max_chars": {"type": "int", "description": "单次返回最大字符数，默认 50000"},
    },
    required=["file_path"],
    examples=[
        "read_pdf_text(file_path='D:/a/paper.pdf')",
        "read_pdf_text(file_path='D:/a/paper.pdf', start_page=3, end_page=5)",
    ],
    category="document",
    danger_level="safe",
    essential_when=("read", "pdf"),
)
def read_pdf_text(
    file_path: str,
    start_page: int = 1,
    end_page: int = 0,
    max_chars: int = 50000,
) -> Dict[str, Any]:
    """读取 PDF 文本。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from pypdf import PdfReader
    except ImportError:
        return {"success": False, "error": "需要安装 pypdf: pip install pypdf"}

    try:
        reader = PdfReader(file_path)
        total = len(reader.pages)

        if start_page < 1:
            start_page = 1
        if end_page <= 0 or end_page > total:
            end_page = total
        if end_page < start_page:
            return {"success": False, "error": f"页码范围无效: {start_page}-{end_page}"}

        parts: List[str] = []
        char_count = 0
        pages_read = 0
        truncated = False

        for page_no in range(start_page, end_page + 1):
            page = reader.pages[page_no - 1]
            text = page.extract_text() or ""
            block = f"\n\n--- 第 {page_no} 页 ---\n{text}"

            if char_count + len(block) > max_chars:
                remaining = max_chars - char_count
                if remaining > 0:
                    parts.append(block[:remaining])
                    char_count = max_chars
                truncated = True
                break

            parts.append(block)
            char_count += len(block)
            pages_read += 1

        content = "".join(parts).strip()

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "total_pages": total,
            "pages_read": pages_read,
            "start_page": start_page,
            "end_page": start_page + pages_read - 1,
            "content": content,
            "char_count": char_count,
            "truncated": truncated,
            "has_more": (start_page + pages_read - 1) < total,
            "next_start_page": (start_page + pages_read) if truncated else None,
            "message": (
                f"读取 {pages_read} 页（共 {total} 页），"
                f"{char_count} 字符"
                + ("，已截断" if truncated else "")
            ),
        }
    except Exception as e:
        return {"success": False, "error": f"PDF 读取失败: {e}"}



@tool(
    name="split_pdf",
    description="把 PDF 按页码范围拆分，或每 N 页拆成一个文件。",
    parameters={
        "file_path": {"type": "str", "description": "PDF 文件路径（必填）"},
        "output_dir": {"type": "str", "description": "输出目录（必填）"},
        "pages_per_file": {"type": "int", "description": "每个文件多少页，默认 1"},
    },
    required=["file_path", "output_dir"],
    examples=[
        "split_pdf(file_path='big.pdf', output_dir='D:/out', pages_per_file=1)",
    ],
    category="document",
    danger_level="medium",
)
def split_pdf(
    file_path: str,
    output_dir: str,
    pages_per_file: int = 1,
) -> Dict[str, Any]:
    """拆分 PDF。"""
    err = _check_path(file_path)
    if err:
        return err
    if pages_per_file < 1:
        return {"success": False, "error": "pages_per_file 必须 >= 1"}
    if not is_safe_path(os.path.abspath(output_dir)):
        return {"success": False, "error": "输出目录受保护"}

    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        return {"success": False, "error": "需要安装 pypdf"}

    try:
        reader = PdfReader(file_path)
        total = len(reader.pages)
        os.makedirs(output_dir, exist_ok=True)
        stem = Path(file_path).stem

        outputs: List[str] = []
        for start in range(0, total, pages_per_file):
            end = min(start + pages_per_file, total)
            writer = PdfWriter()
            for i in range(start, end):
                writer.add_page(reader.pages[i])

            out_path = os.path.join(
                output_dir,
                f"{stem}_p{start + 1}-{end}.pdf",
            )
            with open(out_path, "wb") as f:
                writer.write(f)
            outputs.append(out_path)

        return {
            "success": True,
            "source": os.path.abspath(file_path),
            "total_pages": total,
            "output_files": outputs,
            "file_count": len(outputs),
            "message": f"已拆分为 {len(outputs)} 个文件，输出到 {output_dir}",
        }
    except Exception as e:
        return {"success": False, "error": f"拆分失败: {e}"}


# ═════════════════════════════════════════════════════════════
# Excel 写（不依赖 pandas，用 openpyxl）
# ═════════════════════════════════════════════════════════════


