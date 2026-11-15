"""PPTX 读写工具。"""
from __future__ import annotations
import logging
import os
from typing import Any, Dict, List
from tools import tool
from tools.builtin.docs._common import _check_path

logger = logging.getLogger(__name__)


@tool(
    name="write_pptx",
    description="从 slides 生成 PPTX。slides=[{title, bullets: []}]。",
    parameters={
        "slides": {"type": "list", "description": "[{title, bullets: []}] 列表"},
        "file_path": {"type": "str", "description": "输出 .pptx 路径（必填）"},
    },
    required=["slides", "file_path"],
    category="document",
    danger_level="medium",
    essential_when=("generate", "presentation"),
)
def write_pptx(slides: List[Dict[str, Any]], file_path: str) -> Dict[str, Any]:
    from tools.builtin.fs.file import is_safe_path
    if not is_safe_path(os.path.abspath(file_path)):
        return {"success": False, "error": "路径受保护"}
    if not slides:
        return {"success": False, "error": "slides 为空"}
    try:
        from pptx import Presentation
    except ImportError:
        return {"success": False, "error": "需要 python-pptx"}
    try:
        prs = Presentation()
        layout = prs.slide_layouts[1]
        for s in slides:
            if not isinstance(s, dict):
                continue
            slide = prs.slides.add_slide(layout)
            slide.shapes.title.text = str(s.get("title") or "")
            body = slide.placeholders[1].text_frame
            bullets = s.get("bullets") or []
            body.text = str(bullets[0]) if bullets else ""
            for b in bullets[1:]:
                p = body.add_paragraph()
                p.text = str(b)
        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        prs.save(file_path)
        size = os.path.getsize(file_path)
        return {"success": True, "file_path": os.path.abspath(file_path), "slide_count": len(slides), "size": size}
    except Exception as e:
        return {"success": False, "error": f"PPTX 生成失败: {e}"}


@tool(
    name="read_pptx",
    description="读取 PPTX 的标题和要点。",
    parameters={"file_path": {"type": "str", "description": "PPTX 路径（必填）"}},
    required=["file_path"],
    category="document",
    danger_level="safe",
    essential_when=("read", "presentation"),
)
def read_pptx(file_path: str) -> Dict[str, Any]:
    err = _check_path(file_path)
    if err:
        return err
    try:
        from pptx import Presentation
    except ImportError:
        return {"success": False, "error": "需要 python-pptx"}
    try:
        prs = Presentation(file_path)
        out = []
        for slide in prs.slides:
            title = ""
            bullets = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    tf = shape.text_frame
                    text = tf.text.strip()
                    if not text:
                        continue
                    if not title and shape == slide.shapes.title:
                        title = text
                    else:
                        for p in tf.paragraphs:
                            if p.text.strip():
                                bullets.append(p.text.strip())
            out.append({"title": title, "bullets": bullets})
        return {"success": True, "file_path": os.path.abspath(file_path), "slide_count": len(out), "slides": out}
    except Exception as e:
        return {"success": False, "error": f"PPTX 读取失败: {e}"}