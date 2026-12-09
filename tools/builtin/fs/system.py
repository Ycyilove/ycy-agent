"""系统进程与应用管理工具（C 端通用工具集 · 核心）。

覆盖高频桌面需求：
    - 列出 / 查找进程
    - 终止进程（按 PID 或名称，支持"关闭微信"这类自然语言）
    - 启动应用
    - 查询系统信息（OS / CPU / 内存 / 磁盘）

健壮性设计：
    1. psutil 优先（功能全、跨平台），未安装时自动 fallback 到标准库调用：
       Windows 用 tasklist / taskkill / wmic，Unix 用 ps / kill / pkill。
    2. 所有函数永不向调用方抛异常，统一返回 {"success": bool, ...}。
    3. 终止操作有"关键进程白名单"保护，防止误杀系统进程或 Agent 自身。

安全分级（与 tools/security/policy.py 一致）：
    - 查询类（list/find/info）：danger_level="safe"
    - 终止/启动类（kill/launch）：danger_level="medium"，走审批流程

注意：进程名匹配大小写不敏感；中文应用名（微信/QQ/Chrome...）自动映射到进程名。
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

from tools import tool

_IS_WINDOWS = platform.system() == "Windows"

# ── 中文应用名 → 进程名映射（C 端高频）──
_APP_ALIASES: Dict[str, List[str]] = {
    "微信": ["WeChat.exe", "WeChatAppEx.exe", "wechat"],
    "wechat": ["WeChat.exe", "WeChatAppEx.exe"],
    "qq": ["QQ.exe", "QQ"],
    "支付宝": ["Alipay.exe", "alipay"],
    "chrome": ["chrome.exe", "chrome"],
    "谷歌浏览器": ["chrome.exe"],
    "edge": ["msedge.exe", "msedge"],
    "浏览器": ["msedge.exe", "chrome.exe", "firefox.exe"],
    "firefox": ["firefox.exe", "firefox"],
    "火狐": ["firefox.exe"],
    "vscode": ["Code.exe", "code"],
    "code": ["Code.exe"],
    "钉钉": ["DingTalk.exe", "dingtalk"],
    "企业微信": ["WXWork.exe", "wxwork"],
    "飞书": ["Feishu.exe", "Lark.exe", "feishu"],
    "网易云音乐": ["cloudmusic.exe", "neteasecloudmusic"],
    "qq音乐": ["QQMusic.exe"],
    "腾讯会议": ["WeMeet.exe", "wemeet"],
    "zoom": ["Zoom.exe", "zoom"],
    "spotify": ["Spotify.exe", "spotify"],
    "steam": ["steam.exe", "steam"],
    "explorer": ["explorer.exe"],
    "资源管理器": ["explorer.exe"],
    "notepad": ["notepad.exe", "notepad"],
    "记事本": ["notepad.exe"],
    "excel": ["EXCEL.EXE", "excel"],
    "word": ["WINWORD.EXE", "winword"],
    "powershell": ["powershell.exe", "pwsh.exe"],
    "cmd": ["cmd.exe"],
    "terminal": ["WindowsTerminal.exe", "terminal"],
}

# ── 关键进程白名单（禁止终止，防误杀系统/Agent 自身）──
_PROTECTED_NAMES = frozenset({
    # Windows 系统核心
    "system", "system idle process", "smss.exe", "csrss.exe", "wininit.exe",
    "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "explorer.exe",
    "dwm.exe", "fontdrvhost.exe", "sihost.exe", "taskhostw.exe",
    "ctfmon.exe", "conhost.exe", "runtimebroker.exe", "searchindexer.exe",
    # Agent 自身 / Python 运行时
    "python.exe", "pythonw.exe", "python", "uvicorn", "py.exe",
    # 通用系统
    "init", "kernel", "kthreadd", "systemd",
})

# 允许终止时的最大 PID 批量，避免一次杀太多
_MAX_KILL_BATCH = 20


def _psutil():
    """惰性加载 psutil，未安装返回 None。"""
    try:
        import psutil
        return psutil
    except ImportError:
        return None


def _normalize_name(name: str) -> str:
    return (name or "").strip().lower()


def _expand_app_names(name: str) -> List[str]:
    """把用户输入（含中文别名）展开为候选进程名列表。"""
    key = _normalize_name(name)
    candidates = list(_APP_ALIASES.get(key, []))
    # 保留原输入本身
    candidates.append(name)
    # 去重复
    seen: set = set()
    out: List[str] = []
    for c in candidates:
        ck = _normalize_name(c)
        if ck not in seen:
            seen.add(ck)
            out.append(c)
    return out


def _is_protected(name: str, pid: int = 0) -> bool:
    """进程是否受保护。"""
    n = _normalize_name(name)
    if n in _PROTECTED_NAMES:
        return True
    # 保护当前进程及其父进程链
    if pid and pid == os.getpid():
        return True
    # 名称包含 python/uvicorn 的也保护（避免杀掉 Agent 运行时）
    if "python" in n or "uvicorn" in n:
        return True
    return False


def _proc_list_psutil() -> List[Dict[str, Any]]:
    """用 psutil 列举进程。"""
    ps = _psutil()
    out = []
    for p in ps.process_iter(["pid", "name", "exe", "username", "memory_info"]):
        try:
            info = p.info
            mem = info.get("memory_info")
            out.append({
                "pid": info.get("pid"),
                "name": info.get("name") or "",
                "exe": info.get("exe") or "",
                "user": info.get("username") or "",
                "memory_mb": round(mem.rss / 1024 / 1024, 1) if mem else 0,
            })
        except Exception:
            continue
    return out


def _proc_list_fallback() -> List[Dict[str, Any]]:
    """无 psutil 时用系统命令列举进程。"""
    out: List[Dict[str, Any]] = []
    try:
        if _IS_WINDOWS:
            # CSV 输出：PID,名称,内存
            r = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=15,
                encoding="gbk", errors="replace",
            )
            for line in r.stdout.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) < 2:
                    continue
                pid_str = parts[1].replace('"', "").strip()
                mem_str = parts[4].replace(",", "").replace(" K", "").strip() if len(parts) > 4 else "0"
                try:
                    pid = int(pid_str)
                    mem_kb = int(mem_str) if mem_str.isdigit() else 0
                except ValueError:
                    continue
                out.append({
                    "pid": pid,
                    "name": parts[0].replace('"', ""),
                    "exe": "",
                    "user": "",
                    "memory_mb": round(mem_kb / 1024, 1),
                })
        else:
            r = subprocess.run(
                ["ps", "-eo", "pid,comm,rss,args"],
                capture_output=True, text=True, timeout=15,
            )
            for line in r.stdout.splitlines()[1:]:
                parts = line.split(None, 3)
                if len(parts) < 2:
                    continue
                try:
                    pid = int(parts[0]); rss = int(parts[2])
                except (ValueError, IndexError):
                    continue
                out.append({
                    "pid": pid, "name": parts[1], "exe": "",
                    "user": "", "memory_mb": round(rss / 1024, 1),
                })
    except Exception:
        pass
    return out


def _list_processes() -> List[Dict[str, Any]]:
    if _psutil() is not None:
        return _proc_list_psutil()
    return _proc_list_fallback()


def _kill_by_pid(pid: int, force: bool = False) -> bool:
    """终止单个 PID。返回是否成功。"""
    ps = _psutil()
    if ps is not None:
        try:
            p = ps.Process(pid)
            p.terminate()
            try:
                p.wait(timeout=3)
            except Exception:
                p.kill() if force else None
            return True
        except Exception:
            return False
    # fallback
    try:
        if _IS_WINDOWS:
            cmd = ["taskkill", "/PID", str(pid), "/F" if force else "/T"]
        else:
            cmd = ["kill", "-9" if force else "-15", str(pid)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


@tool(
    name="list_processes",
    description=(
        "列出当前系统运行的进程。可按名称过滤、限制返回数量、按内存排序。"
        "用于查看'微信是否在运行''有哪些浏览器进程'等。"
        "这是只读工具，不会修改任何进程。"
    ),
    parameters={
        "name_filter": {"type": "str", "description": "可选，按进程名过滤（大小写不敏感，支持中文别名如'微信'）"},
        "limit": {"type": "int", "description": "最多返回条数，默认 30"},
        "sort_by_memory": {"type": "bool", "description": "是否按内存占用降序，默认 True"},
    },
    required=[],
    examples=[
        "list_processes()",
        "list_processes(name_filter='微信')",
        "list_processes(name_filter='chrome', limit=10)",
    ],
    category="system",
    danger_level="safe",
    essential_when=("process", "system", "list"),
    capability_tags=("process", "system", "list", "进程"),
)
def list_processes(name_filter: str = "", limit: int = 30, sort_by_memory: bool = True) -> Dict[str, Any]:
    """列出进程。"""
    try:
        procs = _list_processes()
        if name_filter:
            names = _expand_app_names(name_filter)
            needles = [n.lower() for n in names]
            procs = [p for p in procs if any(k in p["name"].lower() for k in needles)]
        if sort_by_memory:
            procs.sort(key=lambda p: -p.get("memory_mb", 0))
        total = len(procs)
        procs = procs[:max(1, min(int(limit), 200))]
        return {
            "success": True,
            "count": total,
            "returned": len(procs),
            "source": "psutil" if _psutil() is not None else "system_cmd",
            "processes": procs,
        }
    except Exception as exc:
        return {"success": False, "error": f"列举进程失败: {type(exc).__name__}: {exc}", "processes": []}


@tool(
    name="find_process",
    description=(
        "按名称查找进程，返回匹配的 PID 列表。支持中文应用名（微信/QQ/Chrome 等）。"
        "在终止进程前用它确认目标 PID。只读工具。"
    ),
    parameters={
        "name": {"type": "str", "description": "进程名或中文应用别名，如'微信'、'WeChat'、'chrome'"},
    },
    required=["name"],
    examples=[
        "find_process(name='微信')",
        "find_process(name='chrome')",
    ],
    category="system",
    danger_level="safe",
    essential_when=("process", "find", "system"),
    capability_tags=("process", "find", "search", "进程"),
)
def find_process(name: str) -> Dict[str, Any]:
    """查找进程。"""
    try:
        if not name or not str(name).strip():
            return {"success": False, "error": "name 不能为空"}
        procs = _list_processes()
        needles = [n.lower() for n in _expand_app_names(str(name))]
        matches = [p for p in procs if any(k in p["name"].lower() for k in needles)]
        return {
            "success": True,
            "name": name,
            "matched": len(matches),
            "processes": [
                {"pid": p["pid"], "name": p["name"], "memory_mb": p.get("memory_mb", 0)}
                for p in matches[:_MAX_KILL_BATCH]
            ],
        }
    except Exception as exc:
        return {"success": False, "error": f"查找进程失败: {type(exc).__name__}: {exc}"}


@tool(
    name="kill_process",
    description=(
        "终止（关闭）一个或多个进程。支持按 PID 或进程名（含中文别名如'微信'）。"
        "例如'关闭微信'→ kill_process(name='微信')。"
        "⚠️ 会终止目标程序，未保存数据可能丢失；系统关键进程与 Python/Agent 自身受保护无法终止。"
        "建议先用 find_process 确认目标。此操作通常需要用户审批。"
    ),
    parameters={
        "pid": {"type": "int", "description": "可选，要终止的进程 PID（与 name 二选一）"},
        "name": {"type": "str", "description": "可选，进程名或中文别名（与 pid 二选一）"},
        "force": {"type": "bool", "description": "是否强制终止（默认 False，先尝试正常关闭）"},
    },
    required=[],
    examples=[
        "kill_process(name='微信')",
        "kill_process(pid=12345)",
        "kill_process(name='chrome', force=True)",
    ],
    category="system",
    danger_level="medium",
    essential_when=("process", "kill", "close", "stop"),
    capability_tags=("process", "kill", "close", "stop", "终止", "关闭"),
)
def kill_process(pid: Optional[int] = None, name: str = "", force: bool = False) -> Dict[str, Any]:
    """终止进程。带白名单保护。"""
    try:
        if pid is None and not (name and str(name).strip()):
            return {"success": False, "error": "必须提供 pid 或 name 之一"}

        targets: List[Dict[str, Any]] = []

        if pid is not None:
            # 按 PID：先查名字做保护判断
            procs = _list_processes()
            proc = next((p for p in procs if p["pid"] == int(pid)), None)
            pname = proc["name"] if proc else ""
            if _is_protected(pname, int(pid)):
                return {
                    "success": False,
                    "error": f"PID {pid} ({pname or '未知'}) 是受保护的系统/运行时进程，拒绝终止",
                    "protected": True,
                }
            targets = [{"pid": int(pid), "name": pname}]
        else:
            # 按名称
            procs = _list_processes()
            needles = [n.lower() for n in _expand_app_names(str(name))]
            matched = [p for p in procs if any(k in p["name"].lower() for k in needles)]
            if not matched:
                return {
                    "success": False,
                    "error": f"未找到匹配 '{name}' 的进程，请先用 list_processes 查看",
                    "matched": 0,
                }
            # 过滤受保护进程
            allowed = [p for p in matched if not _is_protected(p["name"], p["pid"])]
            blocked = [p for p in matched if _is_protected(p["name"], p["pid"])]
            targets = allowed[:_MAX_KILL_BATCH]
            if not targets:
                return {
                    "success": False,
                    "error": f"匹配 '{name}' 的进程均受保护，拒绝终止",
                    "protected": True,
                    "blocked": [p["name"] for p in blocked],
                }

        killed: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for t in targets:
            ok = _kill_by_pid(t["pid"], force=force)
            (killed if ok else failed).append(t)

        result: Dict[str, Any] = {
            "success": len(killed) > 0,
            "killed": killed,
            "failed": failed,
            "requested": len(targets),
        }
        if blocked_count := len(locals().get("blocked", [])):
            result["protected_skipped"] = blocked_count
        if failed:
            result["error"] = f"{len(failed)} 个进程终止失败（可能需要管理员权限或已退出）"
        return result
    except Exception as exc:
        return {"success": False, "error": f"终止进程失败: {type(exc).__name__}: {exc}"}


@tool(
    name="launch_app",
    description=(
        "启动本地应用程序或打开文件/文件夹/URL（用系统默认方式打开）。"
        "例如打开记事本、打开某个 PDF、在浏览器打开网址。"
        "⚠️ 会启动新程序，可能需要用户审批。"
    ),
    parameters={
        "target": {"type": "str", "description": "应用名、文件路径、目录或 URL。如 'notepad'、'C:/data/a.pdf'、'https://example.com'"},
        "args": {"type": "str", "description": "可选，启动参数字符串"},
    },
    required=["target"],
    examples=[
        "launch_app(target='notepad')",
        "launch_app(target='C:/Users/me/Documents/report.pdf')",
        "launch_app(target='https://www.example.com')",
    ],
    category="system",
    danger_level="medium",
    essential_when=("launch", "open", "app"),
    capability_tags=("launch", "open", "app", "启动", "打开"),
)
def launch_app(target: str, args: str = "") -> Dict[str, Any]:
    """启动应用/打开文件。"""
    try:
        if not target or not str(target).strip():
            return {"success": False, "error": "target 不能为空"}
        target = str(target).strip()
        arg_list = args.split() if args else []

        if _IS_WINDOWS:
            # Windows: os.startfile 支持文件/URL/关联程序
            if target.startswith(("http://", "https://", "file://")) or os.path.exists(target):
                os.startfile(target)  # type: ignore[attr-defined]
                return {"success": True, "target": target, "method": "startfile"}
            # 应用名：尝试 which / 常见路径
            import shutil
            exe = shutil.which(target)
            if exe:
                subprocess.Popen([exe] + arg_list, shell=False)
                return {"success": True, "target": exe, "method": "which"}
            # 尝试中文别名
            for candidate in _APP_ALIASES.get(_normalize_name(target), []):
                exe = shutil.which(candidate)
                if exe:
                    subprocess.Popen([exe] + arg_list, shell=False)
                    return {"success": True, "target": exe, "method": "alias"}
            return {
                "success": False,
                "error": f"找不到应用 '{target}'，请提供完整路径或用 find_process 确认进程名",
            }
        else:
            # Unix: xdg-open / open
            opener = "xdg-open" if sys.platform.startswith("linux") else "open"
            import shutil
            if shutil.which(opener):
                subprocess.Popen([opener, target] + arg_list, shell=False)
                return {"success": True, "target": target, "method": opener}
            if shutil.which(target):
                subprocess.Popen([target] + arg_list, shell=False)
                return {"success": True, "target": target, "method": "which"}
            return {"success": False, "error": f"找不到应用或打开方式: {target}"}
    except Exception as exc:
        return {"success": False, "error": f"启动失败: {type(exc).__name__}: {exc}"}


@tool(
    name="get_system_info",
    description=(
        "查询本机系统性能指标：CPU（核心数/使用率）、GPU（型号/显存/利用率）、"
        "内存（总量/可用/占用率）、磁盘（各分区容量/占用率）、操作系统、Python 版本。"
        "用于'看看电脑性能''GPU 占用多少''内存还剩多少''磁盘空间够吗'等。"
        "这是本地只读工具，不需要联网；GPU 信息来自 nvidia-smi 或系统 CIM。"
    ),
    parameters={},
    required=[],
    examples=[
        "get_system_info()",
        "get_system_info()  # 查看 GPU/CPU/内存/磁盘占用",
    ],
    category="system",
    danger_level="safe",
    essential_when=("system", "info", "status", "query", "read"),
    capability_tags=(
        "system", "info", "status", "系统", "性能", "GPU", "CPU",
        "内存", "磁盘", "占用率", "监控",
    ),
)
def _collect_gpu_info() -> Dict[str, Any]:
    """采集 GPU 信息，多路径降级。

    优先级：
        1. nvidia-smi（NVIDIA：名称/显存/利用率/温度，信息最全）
        2. Windows PowerShell CIM Win32_VideoController（通用，名称/显存/驱动）
        3. Linux /sys/class/drm（名称）
        4. macOS system_profiler（名称/显存）
    """
    gpus: List[Dict[str, Any]] = []
    source = "none"

    # 1) NVIDIA：nvidia-smi
    import shutil as _shutil
    if _shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,"
                 "utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=8,
            )
            if r.returncode == 0:
                for line in r.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) < 3:
                        continue
                    def _f(v):
                        try:
                            return float(v)
                        except (ValueError, TypeError):
                            return None
                    gpus.append({
                        "index": int(parts[0]) if parts[0].isdigit() else 0,
                        "name": parts[1],
                        "memory_total_mb": _f(parts[2]),
                        "memory_used_mb": _f(parts[3]) if len(parts) > 3 else None,
                        "usage_percent": _f(parts[4]) if len(parts) > 4 else None,
                        "temperature_c": _f(parts[5]) if len(parts) > 5 else None,
                        "vendor": "NVIDIA",
                    })
                if gpus:
                    source = "nvidia-smi"
        except Exception:
            pass

    # 2) Windows CIM（覆盖 AMD/Intel 集成显卡）
    if not gpus and _IS_WINDOWS:
        try:
            ps_script = (
                "Get-CimInstance Win32_VideoController | "
                "Select-Object Name,AdapterRAM,DriverVersion,CurrentHorizontalResolution,CurrentVerticalResolution | "
                "ConvertTo-Json -Compress"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0 and r.stdout.strip():
                import json as _json
                data = _json.loads(r.stdout.strip())
                if isinstance(data, dict):
                    data = [data]
                for g in data:
                    ram = g.get("AdapterRAM") or 0
                    gpus.append({
                        "name": g.get("Name") or "Unknown GPU",
                        "memory_total_mb": round(ram / 1024 / 1024, 0) if ram else None,
                        "driver_version": g.get("DriverVersion"),
                        "resolution": (
                            f"{g.get('CurrentHorizontalResolution')}x{g.get('CurrentVerticalResolution')}"
                            if g.get("CurrentHorizontalResolution") else None
                        ),
                    })
                if gpus:
                    source = "windows-cim"
        except Exception:
            pass

    # 3) Linux DRM
    if not gpus and sys.platform.startswith("linux"):
        try:
            import glob as _glob
            for d in _glob.glob("/sys/class/drm/card*/device"):
                vendor = os.path.join(d, "vendor")
                if not os.path.exists(vendor):
                    continue
                gpus.append({"name": open(vendor).read().strip(), "vendor": "unknown"})
            if gpus:
                source = "sysfs-drm"
        except Exception:
            pass

    # 4) macOS
    if not gpus and _IS_MAC:
        try:
            r = subprocess.run(
                ["system_profiler", "SPDisplaysDataType"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    if "Chipset Model:" in line or "Vendor:" in line:
                        gpus.append({"name": line.split(":", 1)[1].strip()})
                if gpus:
                    source = "system_profiler"
        except Exception:
            pass

    return {
        "available": bool(gpus),
        "count": len(gpus),
        "source": source,
        "gpus": gpus,
        "note": None if gpus else "未检测到 GPU 或未安装管理工具（nvidia-smi / PowerShell CIM）",
    }


def get_system_info() -> Dict[str, Any]:
    """查询系统信息（含 CPU / 内存 / 磁盘 / GPU）。"""
    result: Dict[str, Any] = {
        "success": True,
        "os": platform.system(),
        "os_version": platform.version(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "machine": platform.machine(),
    }
    # GPU 信息（与 psutil 无关，独立采集）
    result["gpu"] = _collect_gpu_info()
    ps = _psutil()
    if ps is not None:
        try:
            vm = ps.virtual_memory()
            result["memory"] = {
                "total_gb": round(vm.total / 1024**3, 2),
                "available_gb": round(vm.available / 1024**3, 2),
                "used_percent": vm.percent,
            }
            result["cpu"] = {
                "cores": ps.cpu_count(),
                "usage_percent": ps.cpu_percent(interval=0.5),
            }
            disks = []
            for part in ps.disk_partitions():
                try:
                    usage = ps.disk_usage(part.mountpoint)
                    disks.append({
                        "device": part.device,
                        "total_gb": round(usage.total / 1024**3, 1),
                        "free_gb": round(usage.free / 1024**3, 1),
                        "used_percent": usage.percent,
                    })
                except Exception:
                    continue
            result["disks"] = disks[:10]
        except Exception:
            pass
    else:
        result["note"] = "psutil 未安装，内存/CPU/磁盘详情不可用（安装 psutil 后可获取）"
    return result


__all__ = [
    "list_processes", "find_process", "kill_process", "launch_app", "get_system_info",
]
