"""桌面交互工具集（C 端通用工具 · 剪贴板 / 通知 / 打开路径）。

覆盖高频桌面需求：
    - 读取 / 写入系统剪贴板
    - 发送系统通知/提醒
    - 用系统默认程序打开文件或 URL

健壮性设计：
    - 每项能力多路径降级（专用库 → 系统命令 → 结构化失败）
    - 永不抛异常，统一返回 {"success": bool, ...}
    - 依赖全部可选，缺失时给出明确的安装/降级提示

安全分级：
    - 读取剪贴板：medium（可能含敏感信息，走审批）
    - 写入剪贴板 / 通知 / 打开：safe
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from typing import Any, Dict, Optional

from tools import tool

_IS_WINDOWS = platform.system() == "Windows"
_IS_MAC = platform.system() == "Darwin"


# ── 剪贴板 ──

def _clipboard_read() -> Optional[str]:
    """多路径读取剪贴板。"""
    # 路径 1: pyperclip
    try:
        import pyperclip
        return str(pyperclip.paste())
    except Exception:
        pass
    # 路径 2: 平台命令
    try:
        if _IS_WINDOWS:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                return r.stdout
        elif _IS_MAC:
            r = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout
        else:
            r = subprocess.run(["xclip", "-selection", "clipboard", "-o"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout
    except Exception:
        pass
    return None


def _clipboard_write(text: str) -> bool:
    """多路径写入剪贴板。"""
    # 路径 1: pyperclip
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        pass
    # 路径 2: 平台命令
    try:
        if _IS_WINDOWS:
            # 用 PowerShell，通过 stdin 传文本避免转义问题
            ps = (
                "$input | Set-Clipboard"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                input=text, capture_output=True, text=True, timeout=10,
            )
            return r.returncode == 0
        elif _IS_MAC:
            r = subprocess.run(["pbcopy"], input=text, text=True, timeout=10)
            return r.returncode == 0
        else:
            r = subprocess.run(
                ["xclip", "-selection", "clipboard", "-i"],
                input=text, text=True, timeout=10,
            )
            return r.returncode == 0
    except Exception:
        pass
    return False


@tool(
    name="get_clipboard",
    description=(
        "读取系统剪贴板的文本内容。用于'我复制了什么''读取剪贴板里的链接'等。"
        "⚠️ 剪贴板可能包含密码等敏感信息，此操作通常需要用户审批。"
    ),
    parameters={},
    required=[],
    examples=["get_clipboard()"],
    category="desktop",
    danger_level="medium",
    essential_when=("clipboard", "read"),
    capability_tags=("clipboard", "read", "paste", "剪贴板"),
)
def get_clipboard() -> Dict[str, Any]:
    """读取剪贴板。"""
    try:
        text = _clipboard_read()
        if text is None:
            return {
                "success": False,
                "error": (
                    "无法读取剪贴板。Windows 建议安装 pyperclip（pip install pyperclip），"
                    "或确认 PowerShell 可用。"
                ),
            }
        return {"success": True, "text": text, "length": len(text)}
    except Exception as exc:
        return {"success": False, "error": f"读取剪贴板失败: {type(exc).__name__}: {exc}"}


@tool(
    name="set_clipboard",
    description=(
        "把文本写入系统剪贴板。用于'复制这段话''把结果复制到剪贴板'等。"
    ),
    parameters={
        "text": {"type": "str", "description": "要写入剪贴板的文本"},
    },
    required=["text"],
    examples=[
        "set_clipboard(text='Hello World')",
        "set_clipboard(text='https://example.com')",
    ],
    category="desktop",
    danger_level="safe",
    essential_when=("clipboard", "write", "copy"),
    capability_tags=("clipboard", "write", "copy", "复制"),
)
def set_clipboard(text: str) -> Dict[str, Any]:
    """写入剪贴板。"""
    try:
        if text is None:
            return {"success": False, "error": "text 不能为空"}
        text = str(text)
        ok = _clipboard_write(text)
        if not ok:
            return {
                "success": False,
                "error": (
                    "无法写入剪贴板。建议安装 pyperclip（pip install pyperclip）。"
                ),
            }
        return {"success": True, "length": len(text)}
    except Exception as exc:
        return {"success": False, "error": f"写入剪贴板失败: {type(exc).__name__}: {exc}"}


@tool(
    name="send_notification",
    description=(
        "发送一条系统桌面通知/提醒。用于'提醒我做事''弹个通知'等。"
        "通知内容会显示在操作系统通知中心。"
    ),
    parameters={
        "title": {"type": "str", "description": "通知标题"},
        "message": {"type": "str", "description": "通知正文"},
        "duration": {"type": "int", "description": "可选，显示时长（秒），部分平台不支持"},
    },
    required=["title", "message"],
    examples=[
        "send_notification(title='提醒', message='该休息了')",
        "send_notification(title='任务完成', message='报告已生成')",
    ],
    category="desktop",
    danger_level="safe",
    essential_when=("notify", "notification", "remind"),
    capability_tags=("notify", "notification", "remind", "通知", "提醒"),
)
def send_notification(title: str, message: str, duration: int = 5) -> Dict[str, Any]:
    """发送系统通知。"""
    try:
        title = str(title or "通知")
        message = str(message or "")

        # 路径 1: plyer
        try:
            from plyer import notification
            notification.notify(
                title=title, message=message, timeout=max(1, int(duration))
            )
            return {"success": True, "method": "plyer"}
        except Exception:
            pass

        # 路径 2: 平台命令
        try:
            if _IS_WINDOWS:
                # PowerShell Toast（Win10+）
                ps = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $template.GetElementsByTagName('text')
$text.Item(0).AppendChild($template.CreateTextNode('{_esc(title)}')) | Out-Null
$text.Item(1).AppendChild($template.CreateTextNode('{_esc(message)}')) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Agent').Show($toast)
"""
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True, text=True, timeout=15,
                )
                if r.returncode == 0:
                    return {"success": True, "method": "windows_toast"}
            elif _IS_MAC:
                # osascript
                script = f'display notification "{_esc(message)}" with title "{_esc(title)}"'
                r = subprocess.run(["osascript", "-e", script],
                                   capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    return {"success": True, "method": "osascript"}
            else:
                r = subprocess.run(
                    ["notify-send", title, message],
                    capture_output=True, text=True, timeout=10,
                )
                if r.returncode == 0:
                    return {"success": True, "method": "notify-send"}
        except Exception:
            pass

        # 路径 3: 降级为 print（至少让内容可见）
        print(f"[通知] {title}: {message}")
        return {
            "success": False,
            "error": (
                "系统通知不可用（缺少 plyer 或平台通知权限），"
                "已在服务端日志输出通知内容。安装 plyer 可启用桌面通知。"
            ),
            "fallback_printed": True,
        }
    except Exception as exc:
        return {"success": False, "error": f"发送通知失败: {type(exc).__name__}: {exc}"}


def _esc(s: str) -> str:
    """转义 PowerShell / AppleScript 字符串中的特殊字符。"""
    return (s or "").replace("'", "''").replace('"', '\\"').replace("\n", " ")


__all__ = ["get_clipboard", "set_clipboard", "send_notification"]
