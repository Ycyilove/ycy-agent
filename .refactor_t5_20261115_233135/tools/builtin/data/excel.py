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

from tools import tool


logger = logging.getLogger(__name__)


# ── 复用 file.py 的路径保护 ──
try:
    from .file import is_safe_path
except ImportError:
    def is_safe_path(path: str, base_dir: str = None) -> bool:  # type: ignore
        return True


def _check_path(path: str) -> Optional[Dict[str, Any]]:
    """路径安全检查，返回 None 表示通过。"""
    if not os.path.exists(path):
        return {"success": False, "error": f"文件不存在: {path}"}
    if not os.path.isfile(path):
        return {
            "success": False,
            "error": (
                f"路径不是文件（可能是目录或根路径）: {path}。"
                f"请提供具体文件名，例如 D:/data/xxx.pdf"
            ),
        }
    if not is_safe_path(os.path.abspath(path)):
        return {"success": False, "error": f"操作被拒绝：路径受保护: {path}"}
    return None


def _human_size(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


# ═════════════════════════════════════════════════════════════
# PDF
# ═════════════════════════════════════════════════════════════



@tool(
    name="write_excel",
    description=(
        "从 list[dict] 数据生成 Excel 文件（.xlsx）。"
        "如果文件已存在则新建 sheet 或覆盖。"
    ),
    required=["data", "file_path"],
    parameters={
        "data": {"type": "list", "description": "数据（list[dict] 或 list[list]）"},
        "file_path": {"type": "str", "description": "输出 .xlsx 路径（必填）"},
        "sheet_name": {"type": "str", "description": "sheet 名，默认 Sheet1"},
        "columns": {"type": "list", "description": "列顺序（可选，默认取第一行的键）"},
        "overwrite": {"type": "bool", "description": "已存在时是否覆盖，默认 True"},
    },
    examples=[
        "write_excel(data=[{'name':'Tom','age':20}], file_path='out.xlsx')",
    ],
    category="document",
    danger_level="medium",
    essential_when=("generate", "spreadsheet"),
)
def write_excel(
    data: List[Any],
    file_path: str,
    sheet_name: str = "Sheet1",
    columns: Optional[List[str]] = None,
    overwrite: bool = True,
) -> Dict[str, Any]:
    """写 Excel。"""
    logger.info(
        "[dsh][write_excel] enter: file_path=%r sheet=%r rows=%d "
        "columns=%r overwrite=%r",
        file_path, sheet_name, len(data or []),
        columns, overwrite,
    )

    if not data:
        logger.warning("[dsh][write_excel] data empty, abort")
        return {"success": False, "error": "数据为空"}

    if not is_safe_path(os.path.abspath(file_path)):
        logger.warning(
            "[dsh][write_excel] path protected: %r", file_path,
        )
        return {"success": False, "error": "路径受保护"}

    if os.path.exists(file_path) and not overwrite:
        logger.warning(
            "[dsh][write_excel] file exists and overwrite=False: %r",
            file_path,
        )
        return {
            "success": False,
            "error": f"文件已存在: {file_path}（设 overwrite=True 覆盖）",
        }

    try:
        from openpyxl import Workbook
    except ImportError as exc:
        logger.exception("[dsh][write_excel] openpyxl import failed")
        return {"success": False, "error": f"需要安装 openpyxl: {exc}"}

    try:
        # ── 数据形态诊断（不改变行为，只打日志） ──
        first_type = type(data[0]).__name__
        if isinstance(data[0], dict):
            logger.info(
                "[dsh][write_excel] data shape: list[dict], first_keys=%r",
                list(data[0].keys()),
            )
        elif isinstance(data[0], (list, tuple)):
            logger.info(
                "[dsh][write_excel] data shape: list[list], first_len=%d",
                len(data[0]),
            )
        else:
            logger.warning(
                "[dsh][write_excel] data shape unsupported: first_type=%s "
                "first_repr=%r",
                first_type, str(data[0])[:200],
            )
            return {
                "success": False,
                "error": "数据格式不支持（需 list[dict] 或 list[list]）",
            }

        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        logger.info("[dsh][write_excel] dir ready: %r", os.path.dirname(file_path) or ".")

        wb = Workbook()
        ws = wb.active
        ws.title = sheet_name

        if isinstance(data[0], dict):
            if columns is None:
                columns = list(data[0].keys())
            ws.append(columns)
            for row in data:
                ws.append([row.get(c) for c in columns])
        else:  # list / tuple
            for row in data:
                ws.append(list(row))

        logger.info(
            "[dsh][write_excel] sheet filled: sheet=%r rows=%d cols=%r, "
            "saving to %r",
            sheet_name, len(data), columns, file_path,
        )

        try:
            wb.save(file_path)
        except Exception as save_exc:
            logger.exception(
                "[dsh][write_excel] wb.save failed: file_path=%r",
                file_path,
            )
            return {"success": False, "error": f"保存失败: {save_exc}"}

        file_size = os.path.getsize(file_path) if os.path.exists(file_path) else -1
        logger.info(
            "[dsh][write_excel] saved: file_path=%r size=%d bytes",
            file_path, file_size,
        )

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "sheet_name": sheet_name,
            "rows_written": len(data),
            "columns": columns,
            "message": f"已写入 {len(data)} 行到 {file_path}（sheet={sheet_name}）",
            "_debug": {
                "data_shape": (
                    "list[dict]" if isinstance(data[0], dict) else "list[list]"
                ),
                "first_keys": (
                    list(data[0].keys())
                    if isinstance(data[0], dict) else None
                ),
                "file_size": (
                    os.path.getsize(file_path)
                    if os.path.exists(file_path) else -1
                ),
                "dir": os.path.dirname(file_path) or ".",
            },
        }
    except Exception as e:
        logger.exception(
            "[dsh][write_excel] unexpected error: file_path=%r", file_path,
        )
        return {
            "success": False,
            "error": f"写入失败: {e}",
            "_debug": {
                "file_path": file_path,
                "exception_type": type(e).__name__,
                "dir": os.path.dirname(file_path) or ".",
            },
        }


@tool(
    name="edit_excel",
    description=(
        "修改 Excel 里指定单元格的值。"
        "edits 格式：[{'sheet':'Sheet1','cell':'B2','value':100}]"
    ),
    parameters={
        "file_path": {"type": "str", "description": "Excel 路径（必填）"},
        "edits": {"type": "list", "description": "编辑列表（必填）"},
    },
    required=["file_path", "edits"],
    examples=[
        "edit_excel(file_path='a.xlsx', edits=[{'sheet':'Sheet1','cell':'B2','value':100}])",
    ],
    category="document",
    danger_level="medium",
)
def edit_excel(file_path: str, edits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """修改 Excel 单元格。"""
    err = _check_path(file_path)
    if err:
        return err
    if not edits:
        return {"success": False, "error": "edits 为空"}

    try:
        from openpyxl import load_workbook
    except ImportError:
        return {"success": False, "error": "需要安装 openpyxl"}

    try:
        wb = load_workbook(file_path)
        applied = []

        for edit in edits:
            sheet = edit.get("sheet")
            cell = edit.get("cell")
            value = edit.get("value")

            if not sheet or not cell:
                continue
            if sheet not in wb.sheetnames:
                return {"success": False, "error": f"Sheet 不存在: {sheet}"}

            ws = wb[sheet]
            ws[cell] = value
            applied.append({"sheet": sheet, "cell": cell, "value": value})

        wb.save(file_path)

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "edits_applied": len(applied),
            "details": applied,
            "message": f"已修改 {len(applied)} 个单元格",
        }
    except Exception as e:
        return {"success": False, "error": f"编辑失败: {e}"}



@tool(
    name="add_excel_sheet",
    description="往已有 Excel 里新增一个 sheet。",
    parameters={
        "file_path": {"type": "str", "description": "Excel 路径（必填）"},
        "sheet_name": {"type": "str", "description": "新 sheet 名（必填）"},
        "data": {"type": "list", "description": "数据（list[dict] 或 list[list]）"},
    },
    required=["file_path", "sheet_name", "data"],
    examples=[
        "add_excel_sheet(file_path='a.xlsx', sheet_name='Q2', data=[{'x':1}])",
    ],
    category="document",
    danger_level="medium",
)
def add_excel_sheet(
    file_path: str,
    sheet_name: str,
    data: List[Any],
) -> Dict[str, Any]:
    """加 sheet。"""
    err = _check_path(file_path)
    if err:
        return err

    try:
        from openpyxl import load_workbook
    except ImportError:
        return {"success": False, "error": "需要安装 openpyxl"}

    try:
        wb = load_workbook(file_path)
        if sheet_name in wb.sheetnames:
            return {"success": False, "error": f"Sheet 已存在: {sheet_name}"}

        ws = wb.create_sheet(sheet_name)
        if data and isinstance(data[0], dict):
            cols = list(data[0].keys())
            ws.append(cols)
            for row in data:
                ws.append([row.get(c) for c in cols])
        elif data and isinstance(data[0], (list, tuple)):
            for row in data:
                ws.append(list(row))

        wb.save(file_path)

        return {
            "success": True,
            "file_path": os.path.abspath(file_path),
            "sheet_name": sheet_name,
            "rows_written": len(data),
            "all_sheets": wb.sheetnames,
            "message": f"已新增 sheet '{sheet_name}'，写入 {len(data)} 行",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


# ═════════════════════════════════════════════════════════════
# DOCX
# ═════════════════════════════════════════════════════════════


@tool(
    name="read_excel",
    description="读取Excel文件（.xlsx/.xls），支持多sheet、行列预览、基础统计",
    parameters={
        "file_path": {"type": "str", "description": "Excel文件路径"},
        "sheet_name": {"type": "str", "description": "Sheet名称，默认第一个sheet"},
        "max_rows": {"type": "int", "description": "最大读取行数，默认50行"}
    },
    required=["file_path"],
    examples=[
        "read_excel(file_path='data.xlsx')",
        "read_excel(file_path='data.xlsx', sheet_name='Sheet2', max_rows=20)"
    ],
    category="data",
    danger_level="safe",
    essential_when=("read", "spreadsheet")
)
def read_excel(file_path: str, sheet_name: str = None, max_rows: int = 50) -> Dict[str, Any]:
    """读取Excel文件"""
    try:
        import pandas as pd

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        file_size = os.path.getsize(file_path)

        excel_file = pd.ExcelFile(file_path)
        sheet_names = excel_file.sheet_names

        if sheet_name is None:
            sheet_name = sheet_names[0]
        elif sheet_name not in sheet_names:
            return {"success": False, "error": f"Sheet不存在: {sheet_name}"}

        df = pd.read_excel(file_path, sheet_name=sheet_name, nrows=max_rows)

        total_rows = len(pd.read_excel(file_path, sheet_name=sheet_name))
        is_preview = total_rows > max_rows

        column_types = {col: str(dtype) for col, dtype in df.dtypes.items()}

        numeric_cols = df.select_dtypes(include=['number']).columns.tolist()
        categorical_cols = df.select_dtypes(include=['object', 'category']).columns.tolist()

        preview_data = df.head(10).to_dict('records')

        stats = {}
        for col in df.columns:
            col_data = df[col].dropna()
            stats[col] = {
                "dtype": str(df[col].dtype),
                "count": len(col_data),
                "null_count": df[col].isna().sum(),
                "unique_count": df[col].nunique()
            }
            if col in numeric_cols:
                stats[col].update({
                    "min": float(df[col].min()) if not df[col].isna().all() else None,
                    "max": float(df[col].max()) if not df[col].isna().all() else None,
                    "mean": float(df[col].mean()) if not df[col].isna().all() else None
                })

        return {
            "success": True,
            "file_info": {
                "path": file_path,
                "name": os.path.basename(file_path),
                "size": f"{file_size / 1024:.2f} KB",
                "total_sheets": len(sheet_names),
                "sheet_names": sheet_names,
                "current_sheet": sheet_name,
                "total_rows": total_rows,
                "total_columns": len(df.columns),
                "is_preview": is_preview
            },
            "columns": list(df.columns),
            "column_types": column_types,
            "numeric_columns": numeric_cols,
            "categorical_columns": categorical_cols,
            "preview": preview_data,
            "preview_rows": len(preview_data),
            "column_stats": stats,
            "message": f"成功读取Sheet '{sheet_name}' {len(preview_data)} 行数据（ 共 {total_rows} 行）" if is_preview else f"成功读取Sheet '{sheet_name}' 全部 {total_rows} 行数据"
        }

    except ImportError:
        return {"success": False, "error": "需要安装 openpyxl: pip install openpyxl"}
    except Exception as e:
        return {"success": False, "error": str(e)}
