import os
from tools import tool

@tool(
    name="read_log_tail",
    description=(
        "读取日志文件的最后 N 行。"
        "用于排查程序报错、查看最近的操作记录或调试信息。"
        "比 read_file 更高效，适合大日志文件。"
    ),
    parameters={
        "file_path": {"type": "str", "description": "日志文件路径"},
        "lines": {"type": "int", "description": "读取的行数，默认 50"}
    },
    required=["file_path"],
    examples=["read_log_tail(file_path='app.log', lines=100)"],
    category="debug",
    danger_level="safe",
    essential_when=("log", "debug", "error", "trace", "日志", "调试"),
    capability_tags=("log", "debug", "read", "tail", "日志"),
)
def read_log_tail(file_path: str, lines: int = 50) -> str:
    """读取日志文件的最后 N 行。"""
    try:
        if not os.path.exists(file_path):
            return f"❌ 文件不存在: {file_path}"
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            tail_lines = f.readlines()[-lines:]
        if not tail_lines:
            return "✅ 文件为空。"
        return "".join(tail_lines)
    except Exception as e:
        return f"❌ 读取失败: {str(e)}"