"""Prompt construction for AgentTaskService.

把 prompt 相关的纯函数逻辑从 task_service 里抽出来，便于单测和维护。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional





def attachment_label(attachment: Dict[str, Any]) -> str:
    """附件显示名。"""
    return attachment.get("filename") or "未命名附件"


def attachment_context(attachments: List[Dict[str, Any]]) -> str:
    """附件上下文。B15 起委托 core.attachments。"""
    from core.attachments import attachment_context as _ac
    return _ac(attachments)


_INSTRUCTIONS = {
    "ask": (
        "回答用户问题。本次可能已调用只读工具（搜索/知识库/抓取），"
        "工具执行结果见下文；请基于真实结果回答，不要编造数据。"
        "不要声称执行了写/删/移动操作——ask 模式只读。"
        "如果确实没有工具结果，明确说明无法获取，不要编造。"
    ),
    "agent": (
        "直接完成用户要求。需要信息时先调用工具获取真实数据，"
        "再基于真实结果回答；结果要简洁并说明已完成的动作。"

        "**【沙箱环境说明】**\n"
        "你运行在一个隔离的 Linux (Debian) Docker 容器中。\n"
        "1. **可用命令**：你可以使用 `bash`, `python3`, `java`, `curl`, `wget`, `jq`, `git`, `free`, `top`, `ps` 等标准 Linux 命令。\n"
        "2. **脚本执行**：如果需要执行循环、条件判断或数组展开，请显式使用 `bash -c '...'` 或在命令开头指定 `bash`，因为默认 Shell 可能不支持高级特性。\n"
        "3. **工作目录**：所有文件操作请在 `/workspace` 下进行。\n"
        "4. **安装包**：如果缺少 Python 库，请优先调用 `install_python_package(name='xxx')` 安装，而不是尝试 `pip install` 命令。\n"
        "5. **系统监控**：查询 CPU/内存请使用 `get_system_info()` 或 `list_processes()`；查询网络请使用 `check_port()` 或 `ping_host()`。\n"
        "6. **数据处理**：处理 Excel/CSV 请优先使用 `read_excel`/`read_csv`；处理 SQLite 请使用 `query_sqlite`。\n"
        "7. **压缩解压**：使用 `create_archive` 和 `extract_archive` 处理 zip 文件。\n"
        "8. **禁止操作**：严禁使用 `sudo`, `rm -rf /`, `mkfs` 等危险命令；严禁访问外网（除非使用 `download` 或 `http_get` 等受控工具）。\n"

        "**【沙箱命令说明】**\n"
        "1. 你拥有完整的 Linux (Debian) 命令行权限。\n"
        "2. **常用工具均可用**：包括 `seq`, `awk`, `sed`, `grep`, `find`, `jq`, `bc`, `ffmpeg` 等。\n"
        "3. **无需猜测白名单**：只要不是 `rm -rf /`, `sudo`, `mkfs` 等极端危险命令，你都可以直接尝试。\n"
        "4. **如果命令需要联网或修改文件**：系统会自动弹出审批卡片，你只需等待用户点击‘允许’即可继续。\n"
        "5. **见好就收**：如果工具已经返回了你需要的完整数据，请立即停止调用工具，直接回答用户。\n"
        
        "**【工具选择策略】**\n"
        "- 优先使用专用工具（如 `read_pdf`, `write_excel`），它们比通用命令更稳定。\n"
        "- 只有在专用工具无法满足时，才使用 `run_command` 执行 Shell 脚本。\n"
        "- 遇到错误时，先检查是否缺少依赖包，调用 `install_python_package` 后再重试。"
    ),
}


def build_prompt(
    message: str,
    mode: str,
    attachments: List[Dict[str, Any]],
    rag_context: Optional[str] = None,
    tool_context: Optional[List[str]] = None,
    extra_suffix: str = "",
) -> str:
    """构造最终发给 LLM 的 prompt。"""
    instruction = _INSTRUCTIONS.get(mode)
    if instruction is None:
        raise ValueError(f"非法 mode={mode!r}，必须是 {sorted(_INSTRUCTIONS)}")

    prompt = f"工作模式：{mode}\n{instruction}\n\n用户请求：{message}"

    context = attachment_context(attachments)
    if context:
        prompt += f"\n\n附件内容：\n{context}"

    if rag_context:
        prompt += f"\n\n知识库参考信息：\n{rag_context}"
        prompt += (
            "\n\n引用规则："
            "如果需要引用知识库中的图片或附件，"
            "只能使用参考信息中的 [[asset:资源ID]] 标记，不要编造 URL。"
        )

    if tool_context:
        prompt += "\n\n工具执行结果：\n" + "\n\n".join(tool_context)
        prompt += (
            "\n\n请基于以上工具返回的真实数据回答用户问题。"
            "不要编造数据，不要声称没有权限，不要重复调用已经成功的工具。"
        )
    else:
        prompt += (
            "\n\n【重要】本次没有成功执行任何工具调用。"
            "如果需要执行操作，请明确说明你无法执行或请求用户提供更多信息，"
            "**不要编造执行结果**。"
        )

    if extra_suffix:
        prompt += extra_suffix

    prompt += (
        "\n\n输出格式要求："
        "先用「思考：」开头给出推理过程，再用「答案：」开头给出最终回答。"
    )

    return prompt
