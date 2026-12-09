"""工具结果处理层（单一职责）。

负责把工具执行结果（原始 outcome / ToolResult）格式化成给 LLM 与用户看的文本，
以及从 MCP 返回里提取「下一步引导」。

从 tools/core/ 迁出，避免与顶层 core/ 命名冲突：
    - format.py    —— 结果格式化（format_outcome / format_tool_result）
    - guidance/    —— 分层引导提取（extract_guidance）

旧路径 tools.core.format / tools.core.guidance 由 tools/core/ shim 兼容。
"""

from .format import format_outcome, format_tool_result
from .guidance import extract_guidance

__all__ = [
    "format_outcome",
    "format_tool_result",
    "extract_guidance",
]
