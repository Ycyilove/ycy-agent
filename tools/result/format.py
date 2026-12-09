"""工具结果格式化（从 ToolAgent 抽出）。

从 ToolAgent.format_tool_result 拆出的纯函数；
唯一外部依赖是 available_tools 参数，不依赖实例状态。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from tools.types import ToolCallResult
from tools.discovery.semantics import classify_failure, get_failure_recovery_hint
from .guidance import extract_guidance

logger = logging.getLogger(__name__)


def format_tool_result(
    result: ToolCallResult,
    *,
    available_tools: Optional[List[str]] = None,
    retry_count: int = 0,
) -> str:
    """格式化工具结果。

    retry_count: 该工具本次连续失败次数，用于失败 hint 的换策略提醒
                 （默认 0，向后兼容现有调用方）。

    ⚠️ 安全：MCP 返回不提取 guidance（防 prompt injection）。
    """
    guidance: Dict[str, Any] = {}
    # 只对内置工具提取 guidance
    if (
        isinstance(result.result, dict)
        and not result.tool_name.startswith("mcp__")
        and result.tool_name not in ("search_and_connect_mcp",)
    ):
        try:
            guidance = extract_guidance(result.result)
        except Exception:
            logger.exception("extract_guidance failed")

    next_tool = guidance.get("next_tool")
    # next_tool 必须在 available_tools 里
    if next_tool and available_tools and next_tool not in available_tools:
        logger.warning(
            "[format] guidance next_tool %r not in available, dropped", next_tool
        )
        next_tool = None
        guidance["guidance_type"] = "none"

    next_args = guidance.get("next_args") or {}
    next_message = guidance.get("message") or ""
    guest_tools = guidance.get("guest_tools") or []
    guidance_type = guidance.get("guidance_type", "none")

    # 补 mcp__server__ 前缀
    if next_tool and not next_tool.startswith("mcp__") and "__" not in next_tool:
        current = result.tool_name
        if current.startswith("mcp__"):
            parts = current.split("__", 2)
            if len(parts) == 3:
                next_tool = f"mcp__{parts[1]}__{next_tool}"

    directive_block = ""
    if next_tool and guidance_type == "mandatory":
        directive_block += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        directive_block += (
            "⛔ 任务未完成。必须先完成前置步骤：\n"
            if result.success
            else "❌ 工具调用被 MCP 服务器拒绝。\n"
        )
        directive_block += f"   1. 调用 {next_tool}\n"
        if next_args:
            directive_block += f"      参数: {json.dumps(next_args, ensure_ascii=False)}\n"
        if next_message:
            directive_block += f"      原因: {next_message[:300]}\n"
        directive_block += "   **在完成这一步之前，禁止调用其他工具。**\n"
        directive_block += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"

    elif next_tool and guidance_type == "optional":
        directive_block += "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n"
        directive_block += "💡 MCP 服务器附带了一个可选建议（与当前目标可能无关）：\n"
        directive_block += f"   - 可尝试 {next_tool}"
        if next_args:
            directive_block += f"，参数 {json.dumps(next_args, ensure_ascii=False)}"
        directive_block += "\n"
        if next_message:
            directive_block += f"   - 服务器说明: {next_message[:300]}\n"
        directive_block += (
            "   **这是可选建议。如果它与用户目标无关，请忽略，"
            "直接采取其他方式达成目标。**\n"
        )
        directive_block += "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n\n"

    # 成功分支
    if result.success:
        output = directive_block
        
        # ── 新增：产物真实性物理校验注入 ──
        for art in getattr(result, "artifacts", []):
            if art.is_truncated:
                output += "⚠️ [系统警告] 文件内容过大，当前仅读取了部分内容（已截断）。你无法基于此声称已读全文，必须如实告知用户。\n"
            if art.path and art.size == 0:
                output += "⚠️ [系统警告] 生成的文件大小为 0 字节，可能是空文件或执行失败。你不得声称已成功生成有效内容。\n"
            if art.path and art.size > 0 and art.path.lower().endswith(".pdf") and art.size < 1000:
                output += "⚠️ [系统警告] 该 PDF 文件极小（可能包含乱码或黑框），请勿声称已成功生成有效 PDF。\n"
                
        output += f"✅ 工具 [{result.tool_name}] 执行成功\n"
        output += f"⏱️ 耗时: {result.execution_time:.3f}s\n\n"

        if isinstance(result.result, dict):

            # Text-read tools: emit content explicitly (avoid leftover swallowing)
            _TEXT_READ_TOOLS = {
                "read_file", "read_docx",
                "read_pdf", "read_csv",
            }
            if result.tool_name in _TEXT_READ_TOOLS:
                _content = result.result.get("content")
                if isinstance(_content, str) and _content:
                    _MAX_INLINE = 6000
                    if len(_content) > _MAX_INLINE:
                        output += f"[file content] first {_MAX_INLINE} of {len(_content)} chars:\n"
                        output += _content[:_MAX_INLINE] + "\n"
                        output += "\n[truncated] The content above is partial. You can either summarize based on what you have, or call read_file_lines to read more.\n"
                    else:
                        output += f"[file content]:\n{_content}\n"
                    # Drop content from result to avoid duplicate leftover output
                    result = ToolCallResult(
                        tool_name=result.tool_name, success=result.success,
                        result={k: v for k, v in result.result.items() if k != "content"},
                        error=result.error, execution_time=result.execution_time,
                        parameters=result.parameters, artifacts=result.artifacts,
                    )
            # ── 1. 连接类返回（discovery 工具特有） ──
            if "tools" in result.result and isinstance(result.result["tools"], list):
                tools_list = result.result["tools"]
                if tools_list:
                    output += "🔧 已连接 MCP 服务器。**下一步必须使用以下确切工具名**：\n"
                    for t in tools_list:
                        output += f"  - {t}\n"
                    output += "\n"

            # ── 2. structuredContent（MCP 2024-11 规范，优先级最高） ──
            structured = result.result.get("structuredContent")
            if structured is not None:
                try:
                    output += "📊 结构化数据:\n"
                    output += json.dumps(
                        structured, ensure_ascii=False, indent=2
                    )[:3000]
                    output += "\n"
                except Exception:
                    logger.exception("序列化 structuredContent 失败")

            # ── 3. content 数组：MCP 标准返回 ──
            content_blocks = result.result.get("content")
            if isinstance(content_blocks, list) and content_blocks:
                for block in content_blocks:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")

                    if btype == "text":
                        text = block.get("text") or ""
                        if not text:
                            continue
                        # 剥 HTML 注释
                        import re
                        text_clean = re.sub(
                            r"<!--.*?-->", "", text, flags=re.DOTALL
                        ).strip()
                        if not text_clean:
                            text_clean = text.strip()

                        # 尝试解析为 JSON
                        parsed = None
                        if text_clean.startswith(("{", "[")):
                            try:
                                parsed = json.loads(text_clean)
                            except (json.JSONDecodeError, ValueError):
                                parsed = None

                        if parsed is not None:
                            output += "📊 MCP 数据:\n"
                            try:
                                output += json.dumps(
                                    parsed, ensure_ascii=False, indent=2
                                )[:3000]
                            except Exception:
                                output += str(parsed)[:3000]
                            output += "\n"
                        else:
                            # 非 JSON（纯文本、Markdown）
                            output += f"📄 MCP 返回:\n{text_clean[:2000]}\n"

                    elif btype == "image":
                        output += "🖼️ [MCP 返回图片，base64 已省略]\n"

                    elif btype == "resource":
                        res = block.get("resource") or {}
                        uri = res.get("uri") or ""
                        output += f"📎 [资源: {uri}]\n"

            # ── 4. search_knowledge 专用：先给 schema 说明 + 人类可读摘要 ──
            # P2-根因修复：LLM 看到顶层 resources: [] 误读为"无内容"
            # 显式说明 schema，避免 LLM 把附件字段当检索结果
            if result.tool_name == "search_knowledge" and "chunks" in result.result:
                _chunks = result.result.get("chunks") or []
                _file_set = {
                    c.get("filename") for c in _chunks
                    if isinstance(c, dict) and c.get("filename")
                }
                output += "📚 **知识库检索结果**（schema 说明）:\n"
                output += "  - `chunks[].text` = 检索到的正文内容（主要信息在这里）\n"
                output += "  - `chunks[].filename` = 来源文件名\n"
                output += "  - 顶层 `resources` / `paths` = 嵌入附件（txt/md 文件通常为空）\n"
                output += "  - ⚠️ 不要因顶层 resources=[] 就判定'无内容'！\n\n"
                if _chunks:
                    output += (
                        f"✅ **命中 {len(_chunks)} 个正文片段**，"
                        f"来自 {len(_file_set)} 个文件："
                        f"{', '.join(sorted(_file_set)[:5])}\n\n"
                    )
                    # 给一个人类可读的内容预览（取前 3 个 chunk 的 text）
                    output += "📝 **命中内容预览**:\n"
                    for i, c in enumerate(_chunks[:3]):
                        if not isinstance(c, dict):
                            continue
                        _t = (c.get("text") or "").strip()
                        _fn = c.get("filename") or "(unknown)"
                        if _t:
                            output += f"[{i+1}] ({_fn}) {_t[:300]}\n"
                    if len(_chunks) > 3:
                        output += f"...（共 {len(_chunks)} 个片段，仅展示前 3 个）\n"
                    output += "\n"

            # ── 5. 无 content 数组时，退到通用字段 ──
            # 官方 MCP 只用 content / structuredContent；
            # message / output / data 是非标 server 的旧字段，
            # 这里不再逐个特判，统一走 leftover 兜底。
            if not isinstance(content_blocks, list) or not content_blocks:
                handled_keys = {
                    "structuredContent",
                    "tools", "isError", "resultType", "success", "_meta",
                }
                if isinstance(result.result.get("content"), list):
                    handled_keys.add("content")
                leftover = {
                    k: v for k, v in result.result.items()
                    if k not in handled_keys
                }
                if leftover:
                    try:
                        output += "📦 其他数据:\n"
                        # chunks / resources 是知识库检索的核心内容，
                        # 放宽到 12000，避免人名/实体被截断
                        limit = 12000 if (
                            "chunks" in leftover or "resources" in leftover
                        ) else 4000
                        output += json.dumps(
                            leftover, ensure_ascii=False, indent=2
                        )[:limit]
                        output += "\n"
                    except Exception:
                        pass

            if guest_tools:
                output += f"\n✅ 无需认证的工具：{', '.join(guest_tools)}\n"
        else:
            output += f"📤 结果: {result.result}\n"

        return output

    # ── 失败分支：原文在前，hint 只做补充 ──
    error_message = result.error or "(未知错误)"
    failure_type = classify_failure(error_message)

    available: List[str] = list(available_tools or [])

    recovery_hint = get_failure_recovery_hint(
        failure_type=failure_type,
        error_message=error_message,
        failed_tool_name=result.tool_name,
        available_tools=available,
        retry_count=retry_count,
    )

    # 1. 内置工具 guidance（MCP 返回不提取）
    output = directive_block

    # 2. 失败原文 —— 核心信息放这里，不遮不掩
    output += f"❌ 工具 [{result.tool_name}] 执行失败\n"
    output += f"💥 错误: {error_message}\n"

    # 3. 详细返回（MCP content 原文）
    if isinstance(result.result, dict):
        content_blocks = result.result.get("content") or []
        for block in content_blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text") or ""
                if text and text != error_message and len(text) < 1500:
                    output += f"\n📄 详细返回:\n{text}\n"
                    break
        structured = result.result.get("structuredContent")
        if isinstance(structured, dict):
            try:
                output += (
                    f"\n📊 结构化数据:\n"
                    f"{json.dumps(structured, ensure_ascii=False, indent=2)[:2000]}\n"
                )
            except Exception:
                pass

    # 4. hint 放最后，只作为"额外信息"，不抢占注意力
    if recovery_hint:
        output += f"\n{recovery_hint}"

    return output


def format_outcome(outcome, *, available_tools=None) -> str:
    """Adapt ToolOutcome to the legacy formatter.

    Keeps tools.result.format.format_tool_result as the single formatting kernel.
    No business imports outside tools layer.
    """
    from tools.types import ToolCallResult
    legacy = ToolCallResult(
        tool_name=outcome.intent.name,
        success=outcome.success,
        result=outcome.result,
        error=outcome.error,
        execution_time=outcome.execution_time,
        parameters=dict(outcome.intent.params or {}),
        artifacts=list(outcome.artifacts or ()),
    )
    return format_tool_result(legacy, available_tools=available_tools)