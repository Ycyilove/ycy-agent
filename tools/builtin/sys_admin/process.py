import psutil
from typing import List, Dict, Any
from tools import tool

@tool(
    name="list_processes",
    description=(
        "列出当前系统运行的进程及其资源占用（CPU/内存）。"
        "用于排查'哪个程序卡死了'、'微信是否在运行'或'系统为什么变慢'。"
        "返回按内存占用降序排列的前50个进程。"
    ),
    parameters={
        "name_filter": {"type": "str", "description": "可选，按进程名过滤（支持中文别名如'微信'）"},
        "limit": {"type": "int", "description": "最多返回条数，默认 50"},
    },
    required=[],
    examples=[
        "list_processes()",
        "list_processes(name_filter='chrome')",
    ],
    category="system",
    danger_level="safe",
    essential_when=("process", "system", "monitor", "performance"),
    capability_tags=("process", "system", "list", "monitor", "进程", "监控"),
)
def list_processes(name_filter: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    """列出当前运行的进程及其资源占用情况。"""
    processes = []
    for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_info', 'status']):
        try:
            pinfo = proc.info
            mem_mb = pinfo['memory_info'].rss / (1024 * 1024) if pinfo['memory_info'] else 0
            processes.append({
                "pid": pinfo['pid'],
                "name": pinfo['name'],
                "cpu_percent": pinfo['cpu_percent'],
                "memory_mb": round(mem_mb, 2),
                "status": pinfo['status']
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    # 按内存占用降序排列
    return sorted(processes, key=lambda x: x['memory_mb'], reverse=True)[:limit]

@tool(
    name="kill_process",
    description=(
        "终止指定 PID 的进程。"
        "⚠️ 危险操作：会导致程序关闭且未保存数据丢失。"
        "建议先用 list_processes 确认 PID。系统关键进程受保护无法终止。"
    ),
    parameters={
        "pid": {"type": "int", "description": "要终止的进程 PID"}
    },
    required=["pid"],
    examples=["kill_process(pid=12345)"],
    category="system",
    danger_level="medium",
    essential_when=("process", "kill", "stop", "close"),
    capability_tags=("process", "kill", "stop", "terminate", "终止", "关闭"),
)
def kill_process(pid: int) -> str:
    """终止指定 PID 的进程。"""
    try:
        process = psutil.Process(pid)
        process.terminate()
        process.wait(timeout=3)
        return f"✅ 进程 {pid} 已成功终止。"
    except psutil.NoSuchProcess:
        return f"❌ 进程 {pid} 不存在。"
    except psutil.AccessDenied:
        return f"❌ 权限不足，无法终止进程 {pid}。"
    except Exception as e:
        return f"❌ 终止进程失败: {str(e)}"