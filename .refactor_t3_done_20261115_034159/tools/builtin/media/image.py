"""read_image: 读图片返回 base64。Pillow 可用时按 max_size 缩放。"""
from __future__ import annotations

import base64
import io
import logging
import mimetypes
import os
from typing import Any, Dict

from tools import tool
from tools.builtin.fs.file import is_safe_path

logger = logging.getLogger(__name__)

_ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
_MAX_BYTES = 20 * 1024 * 1024


def _guess_mime(path: str) -> str:
    mime, _ = mimetypes.guess_type(path)
    if mime and mime.startswith("image/"):
        return mime
    ext = os.path.splitext(path)[1].lower()
    return {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        ".ico": "image/x-icon",
    }.get(ext, "application/octet-stream")


@tool(
    name="read_image",
    description=(
        "读取图片并返回 base64（供 LLM 多模态看）。"
        "Pillow 可用时按 max_size 缩放，否则直接返回原图 base64。"
    ),
    parameters={
        "file_path": {"type": "str", "description": "图片路径"},
        "max_size": {"type": "int", "description": "最长边像素上限，默认 2048"},
    },
    required=["file_path"],
    category="media",
    danger_level="safe",
    resource_kinds=["image"],
)
def read_image(file_path: str, max_size: int = 2048) -> Dict[str, Any]:
    """读图片。"""
    if not os.path.isfile(file_path):
        return {"success": False, "error": f"文件不存在: {file_path}"}
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in _ALLOWED_EXTS:
        return {"success": False, "error": f"不支持的图片格式: {ext}"}
    if not is_safe_path(os.path.abspath(file_path)):
        return {"success": False, "error": "路径受保护"}

    try:
        size = os.path.getsize(file_path)
        if size > _MAX_BYTES:
            return {"success": False, "error": f"文件超过 {_MAX_BYTES} bytes"}
    except OSError as e:
        return {"success": False, "error": f"stat 失败: {e}"}

    mime = _guess_mime(file_path)
    width = height = None
    data: bytes

    try:
        from PIL import Image  # type: ignore
        with Image.open(file_path) as im:
            width, height = im.size
            if max(width, height) > max_size:
                im.thumbnail((max_size, max_size))
                buf = io.BytesIO()
                fmt = "PNG" if mime == "image/png" else "JPEG"
                if fmt == "JPEG" and im.mode in ("RGBA", "P"):
                    im = im.convert("RGB")
                im.save(buf, format=fmt, optimize=True)
                data = buf.getvalue()
                if fmt == "JPEG":
                    mime = "image/jpeg"
            else:
                with open(file_path, "rb") as f:
                    data = f.read()
    except ImportError:
        with open(file_path, "rb") as f:
            data = f.read()
    except Exception as e:
        logger.exception("[read_image] PIL failed, fallback raw")
        try:
            with open(file_path, "rb") as f:
                data = f.read()
        except Exception as e2:
            return {"success": False, "error": f"读取失败: {e2}"}

    return {
        "success": True,
        "mime": mime,
        "base64": base64.b64encode(data).decode("ascii"),
        "width": width,
        "height": height,
        "size": len(data),
        "original_size": size,
        "file_path": os.path.abspath(file_path),
    }