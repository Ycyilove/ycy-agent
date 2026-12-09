"""AgentOrchestrator 的 run Mixin：主循环 + 所有辅助方法。

从 core.py 按行号提取（B8-d-1），方法体零改动。
依赖：
    - _read_tool_schema / _format_discovery_schema_brief：本文件（RunMixin）
    - _validate_done / _assess_result / _collect_verification：AssessMixin
    - _decide / _select_shortlist / _format_tool_directory：DecisionMixin
    - _fill_params：FillParamsMixin
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from infra.debug_log.llm import dump_llm_call

from .prompt import ORCHESTRATOR_PROMPT
from .state import OrchestratorState, params_key
from tools.types import ToolCallRequest, ToolCallResult
from tools.idempotency import classify_tool_idempotency
from .helpers import _SucceededSeqView, _norm_filename
from .task_types import (
    AssessResult, GapKind, StopReason, TaskType, can_upgrade,
)
from .validator import requires_tool_call
from .task_classifier import classify_task
from .audit import run_audit, collect_evidence
from .decision import OrchestratorStep
from core.llm.provider import ContextLengthExceeded

logger = logging.getLogger(__name__)


class RunMixin:
    """主循环 + 辅助方法。self 是 AgentOrchestrator。"""

    _STEP_TOOL_RE = re.compile(r"Step\s+\d+:\s*([A-Za-z0-9_\-]+)\(")

    @classmethod
    def _summarize_early_steps(cls, older: List[str]) -> str:
        """把较早的历史折叠成一行确定性摘要（不调 LLM）。

        只保留"涉及哪些工具 / 哪些失败过"，细节交给
        describe_recent_attempts + last_thinking。
        """
        tools: List[str] = []
        failed: List[str] = []
        for entry in older:
            m = cls._STEP_TOOL_RE.search(entry or "")
            if not m:
                continue
            name = m.group(1)
            if name not in tools:
                tools.append(name)
            if ("失败" in entry) or ("❌" in entry):
                if name not in failed:
                    failed.append(name)
        msg = f"...(较早 {len(older)} 步已折叠"
        if tools:
            msg += f"；涉及工具：{', '.join(tools[:8])}"
        if failed:
            msg += f"；失败工具：{', '.join(failed[:5])}"
        return msg + ")"

    def _format_history(self, history: List[str], goal: str, state: OrchestratorState) -> str:
        reminder = (
            f"## 提醒\n"
            f"你的当前目标是：{goal}\n"
            f"如果某条路径明显偏离这个目标，不要继续沿着它走。\n\n"
            f"## 最近已尝试\n"
            f"{state.describe_recent_attempts()}"
        )
        if not history:
            return f"(尚无步骤)\n\n{reminder}"

        # ── 历史确定性压缩（2026-12-09）──
        # 长任务的历史会线性膨胀；只保留最近 N 步原文，
        # 更早的折叠成"涉及工具/失败工具"一行，避免早期细节淹没近期状态。
        keep = max(1, int(getattr(self, "_compact_keep_recent", 5)))
        trigger = max(keep * 2, 10)
        if len(history) > trigger:
            older = history[:-keep]
            recent = history[-keep:]
            body = self._summarize_early_steps(older) + "\n" + "\n".join(recent)
        else:
            body = "\n".join(history)
        return f"{body}\n\n{reminder}"

    def _parse_json(self, text: str) -> Optional[dict]:
        """从模型输出里提取第一个合法 JSON 对象。"""
        if not text:
            return None
        clean = text.strip()

        if clean.startswith("```json"):
            clean = clean[7:]
        if clean.startswith("```"):
            clean = clean[3:]
        if clean.endswith("```"):
            clean = clean[:-3]
        clean = clean.strip()

        try:
            data = json.loads(clean)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass

        decoder = json.JSONDecoder()
        idx = 0
        while idx < len(clean):
            pos = clean.find("{", idx)
            if pos < 0:
                break
            try:
                obj, end = decoder.raw_decode(clean, pos)
                if isinstance(obj, dict):
                    return obj
                idx = end
            except json.JSONDecodeError:
                idx = pos + 1

        return None

    _SCENE_BLOCKLIST = {
        "code": {"mysql_query", "mysql_execute", "edit_excel", "write_excel",
                 "read_csv", "read_excel", "convert_file_format"},
        "data": {"mysql_query", "mysql_execute", "search_content",
                 "search_files", "edit_file", "write_file"},
        "web": {"mysql_query", "mysql_execute", "edit_excel", "write_excel",
                "read_csv", "read_excel", "edit_file", "write_file",
                "search_content", "search_files"},
    }

    @staticmethod
    def _is_external_fact_query(goal: str) -> bool:
        """结构化判断是否需要外部信息。"""
        if not goal:
            return False
        g = goal.lower()
        _TIME_SENSITIVE = (
            "实时", "最新", "今天", "现在", "当前", "刚刚",
            "news", "latest", "realtime", "today", "now",
        )
        if any(k in g for k in _TIME_SENSITIVE):
            return True
        from tools.orchestration.validator import _looks_like_external_fact_query
        return _looks_like_external_fact_query(goal)

    _SOURCE_BUCKET_RULES = (
        ("official", (
            "gov", "edu", "official", "docs.", "/docs/", "/api/",
            "openai.com", "anthropic.com", "deepseek.com", "github.com",
            "arxiv.org", "nature.com", "science.org",
        )),
        ("news", (
            "news", "reuters", "bloomberg", "techcrunch", "theverge",
            "36kr", "sina", "sohu", "163.com", "bbc", "cnn",
        )),
        ("forum", (
            "reddit", "stackoverflow", "zhihu", "v2ex", "discourse",
            "forum", "bbs", "community", "discuss", "hackernews",
            "news.ycombinator", "stackexchange", "github.com/issues",
        )),
        ("blog", (
            "medium.com", "substack", "blog", "wordpress", "csdn",
            "juejin", "cnblogs", "dev.to", "hashnode",
        )),
    )

    _TIER_LABELS = {
        "official": "官方/一手（权威最高）",
        "news": "新闻/媒体（时效强，权威中）",
        "forum": "论坛/社区（一手经验，权威低但细节多）",
        "blog": "博客/个人（主观，权威低）",
        "unknown": "其他/未分类",
    }

    @classmethod
    def _bucket_source_url(cls, url: str) -> str:
        if not url:
            return "unknown"
        low = url.lower()
        for bucket, keywords in cls._SOURCE_BUCKET_RULES:
            if any(k in low for k in keywords):
                return bucket
        return "unknown"

    @classmethod
    def _extract_web_results(cls, payload: Any) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        if not isinstance(payload, dict):
            return items

        def _collect(seq):
            if not isinstance(seq, list):
                return
            for r in seq:
                if isinstance(r, dict) and r.get("url"):
                    items.append({
                        "url": r["url"],
                        "title": r.get("title") or "",
                        "content": str(r.get("content") or "")[:800],
                        "score": r.get("score"),
                    })

        _collect(payload.get("results"))
        sc = payload.get("structuredContent")
        if isinstance(sc, dict):
            _collect(sc.get("results"))
        if payload.get("url") and payload.get("content"):
            items.append({
                "url": payload["url"],
                "title": payload.get("title") or "",
                "content": str(payload["content"])[:800],
                "score": None,
            })
        return items

    @classmethod
    def _bucket_web_results(cls, payload: Any) -> Dict[str, List[Dict[str, Any]]]:
        bucketed: Dict[str, List[Dict[str, Any]]] = {}
        for it in cls._extract_web_results(payload):
            b = cls._bucket_source_url(it["url"])
            bucketed.setdefault(b, []).append(it)
        return bucketed

    @classmethod
    def _filter_builtin_by_scene(cls, goal: str, tools: Dict[str, Any]) -> Dict[str, Any]:
        """按 goal 场景过滤内置工具，排除明显无关的（mysql/excel 等）。"""
        if not goal:
            return tools
        g = goal.lower()

        scene = None
        if any(k in g for k in ("修复", "代码", "bug", "单元测试", "pytest",
                                ".py", ".js", ".ts", "重构", "函数")):
            scene = "code"
        elif any(k in g for k in ("excel", "csv", "表格", "数据", "统计")):
            scene = "data"
        elif any(k in g for k in ("网页", "新闻", "最新", "url", "web")):
            scene = "web"
        elif any(k in g for k in ("数据库", "sql", "mysql", "查询表")):
            scene = "db"

        if scene is None:
            return tools

        blocklist = cls._SCENE_BLOCKLIST.get(scene, set())
        filtered = {n: m for n, m in tools.items() if n not in blocklist}

        _removed = set(tools.keys()) - set(filtered.keys())
        logger.info(
            "[dsh][orchestrator][debug] filter_builtin_by_scene: "
            "scene=%s, before=%d, after=%d, removed=%r",
            scene, len(tools), len(filtered), sorted(_removed),
        )

        return filtered or tools

    @classmethod
    def _scene_blocklist(cls, goal: str) -> set:
        """返回当前 scene 下应降权的工具名集合（不剔除）。

        复用 _filter_builtin_by_scene 的 scene 判定（L201-210），
        只返回 blocklist，不剔除。调用方用 weight_overrides={n: 0.5} 降权。

        改进 3：scene 软过滤（"生成 PPT，另外提 Excel" -> scene=data，
        write_excel 降权 0.5 但不剔除，避免硬 blocklist 误杀）。
        """
        if not goal:
            return set()
        g = goal.lower()

        scene = None
        if any(k in g for k in ("\u4fee\u590d", "\u4ee3\u7801", "bug", "\u5355\u5143\u6d4b\u8bd5", "pytest",
                                ".py", ".js", ".ts", "\u91cd\u6784", "\u51fd\u6570")):
            scene = "code"
        elif any(k in g for k in ("excel", "csv", "\u8868\u683c", "\u6570\u636e", "\u7edf\u8ba1")):
            scene = "data"
        elif any(k in g for k in ("\u7f51\u9875", "\u65b0\u95fb", "\u6700\u65b0", "url", "web")):
            scene = "web"
        elif any(k in g for k in ("\u6570\u636e\u5e93", "sql", "mysql", "\u67e5\u8be2\u8868")):
            scene = "db"

        if scene is None:
            return set()

        blocklist = set(cls._SCENE_BLOCKLIST.get(scene, set()))
        if blocklist:
            logger.info(
                "[dsh][orchestrator] scene=%s soft-blocklist=%r (downweight only)",
                scene, sorted(blocklist),
            )
        return blocklist


    def _intercept_call(
        self,
        tool_name: str,
        params: Dict[str, Any],
        state: OrchestratorState,
        tools: Dict[str, Any],
    ) -> Optional[str]:
        """幂等拦截 + 失败预算拦截。

        修复（2026-12-07）：原实现只拦重复参数，参数一变计数就失效，
        导致 tavily_search 换 5 次参数仍循环。现在按「工具名」累计失败，
        达到预算后强制换工具/结束。
        """
        if tool_name in self._MCP_DISCOVERY_TOOLS:
            count = getattr(state, "discovery_count", 0)
            if count >= 5:
                return (
                    f"⛔ 本任务已调用 discovery {count} 次，达到上限。\n"
                    f"**下一步**：用已连接的工具，或 done=true 告诉用户"
                    f"找不到合适的外部服务。"
                )

        # ── 失败预算：按工具名累计（忽略参数变化）──
        failures_by_tool = getattr(state, "_tool_failure_counts", None)
        if failures_by_tool is None:
            failures_by_tool = {}
            state._tool_failure_counts = failures_by_tool
        fail_count = failures_by_tool.get(tool_name, 0)
        budget = 3
        if fail_count >= budget:
            return (
                f"⛔ 工具 {tool_name} 已连续失败 {fail_count} 次，达到重试预算。"
                f"**禁止再次调用该工具**（换参数也没用）。\n"
                f"**下一步**：换用其它工具；若没有可用工具，直接 done=true "
                f"并向用户说明无法完成。不要反复重试同一工具。"
            )

        metadata = tools.get(tool_name)
        idem = classify_tool_idempotency(tool_name, metadata)

        if idem == "none" and state.has_succeeded(tool_name, params):
            prev_step = state.successful_calls[(tool_name, params_key(params))]
            # 通用：告诉 LLM 哪个参数没变 + 该改什么，不是只说"禁止重复"
            _param_hint = ""
            try:
                if isinstance(params, dict):
                    _keys = sorted(params.keys())
                    _param_hint = (
                        f"\n  上次的参数键：{_keys}。"
                        f"如果要重试，**必须修改其中至少一个值**"
                        f"（例如数组里的 operation 名、file_path、output_path 等）。"
                    )
            except Exception:
                pass
            return (
                f"⛔ 非幂等工具 {tool_name} 已在 Step {prev_step} 成功调用过"
                f"（参数完全相同），禁止重复调用。"
                f"{_param_hint}\n"
                f"  如果上次返回的是'操作名无效'，请先看工具描述里的「合法值」列表，"
                f"换一个合法的 operation 名重试；否则换工具或 done=true。"
            )

        if (
            idem == "conditional"
            and state.last_successful_call_key is not None
            and (tool_name, params_key(params)) == state.last_successful_call_key
        ):
            if tool_name == "search_knowledge":
                q = params.get("query", "")
                if q:
                    state.searched_queries.add(q)
            return (
                f"⚠️ 条件幂等工具 {tool_name} 与上一步成功调用完全相同"
                f"（参数相同，中间无其他成功调用），已跳过。使用上一步的结果。\n"
                f"**下一步请换一个未搜过的 query**（已搜过：{sorted(state.searched_queries)}）"
            )

        return None

    @staticmethod
    def _extract_enum_from_error(result: Any) -> Dict[str, List[str]]:
        """通用：从工具返回的错误里提取合法枚举值。

        P2-修复：扩展了多种常见 API 错误格式识别：
            - "Tool desconocida o no soportada: 'None'. Disponibles: ['render_document', ...]"
            - "Invalid search depth. Must be 'ultra-fast', 'fast', 'basic' or 'advanced'."
            - "xxx must be one of: 'a', 'b', 'c'"
            - "Valid values: ['a', 'b', 'c']"
        提取枚举列表，返回 {tool_name: [合法值, ...]}，调用方存入 state.known_enums。
        """
        import re as _re
        import json as _json
        if result is None:
            return {}
        tool_name = getattr(result, "tool_name", None)
        if not tool_name:
            return {}

        blobs: List[str] = []
        err = getattr(result, "error", None)
        if err:
            blobs.append(str(err))
        payload = getattr(result, "result", None)
        if isinstance(payload, dict):
            for block in (payload.get("content") or []):
                if isinstance(block, dict) and block.get("text"):
                    blobs.append(str(block["text"]))
            try:
                blobs.append(_json.dumps(payload, ensure_ascii=False, default=str))
            except Exception:
                pass
        elif payload is not None:
            blobs.append(str(payload))

        # 多组正则覆盖不同 API 的枚举错误格式
        _PATTERNS = [
            # 1. Disponibles / Available / supported / options / valid values : [items]
            _re.compile(
                r"(?:Disponibles|Available|supported|options?|valid\s+values?)\s*[:=]\s*\[([^\]]+)\]",
                _re.IGNORECASE,
            ),
            # 2. Must be 'a', 'b', 'c' or 'd'   ← Tavily 格式！
            _re.compile(
                r"(?:must\s+be|should\s+be|valid\s+options?|choose\s+from)\s*[:=]?\s*"
                r"((?:'[^']+'\s*(?:,\s*|\s+or\s+|\s+und\s+))+['\"]?[^'\"]+['\"]?)",
                _re.IGNORECASE,
            ),
            # 3. Must be one of: 'a', 'b', 'c'
            _re.compile(
                r"(?:must\s+be|should\s+be)\s+(?:one\s+of|among|from)\s*[:=]?\s*"
                r"((?:'[^']+'\s*(?:,\s*|\s+or\s+))+['\"]?[^'\"]+['\"]?)",
                _re.IGNORECASE,
            ),
        ]

        def _parse_quoted_list(raw: str) -> List[str]:
            """从 'a', 'b', 'c' or 'd' 或 "a", "b", "c" 格式里解析。"""
            # 提取所有被引号包裹的 token
            quotes = _re.findall(r"['\"]([^'\"]+)['\"]", raw)
            if quotes:
                return [q.strip() for q in quotes if q.strip()]
            # 退而求其次：按逗号/ or / und 分割
            parts = _re.split(r",|\s+or\s+|\s+und\s+", raw)
            return [p.strip(" '\"") for p in parts if p.strip(" '\"")]

        found: List[str] = []
        for blob in blobs:
            for pat in _PATTERNS:
                for m in pat.finditer(blob):
                    raw = m.group(1)
                    if "[" in raw and "]" in raw:
                        # 方括号格式：直接 split
                        items = [
                            _re.sub(r"^[\s'\"]+|[\s'\"]+$", "", x)
                            for x in raw.split(",")
                        ]
                        items = [x for x in items if x]
                    else:
                        items = _parse_quoted_list(raw)
                    if items:
                        found = items
                        break
                if found:
                    break
            if found:
                break

        # ── L2 通用 fallback：正则全没匹配到时，暴力抓所有引号 token ──
        # 覆盖完全陌生的 API 错误格式，比如 "ValueError: depth must be one of ultra-fast or fast"
        if not found:
            for blob in blobs:
                # 抓所有引号包裹的短 token（2-20 字符，排除 JSON 引号和路径）
                _quoted = _re.findall(r"['\"]([a-zA-Z][a-zA-Z0-9_\-]{1,20})['\"]", blob)
                # 过滤掉太通用的词（参数名、错误关键字）
                _SKIP = {
                    "error", "invalid", "valid", "value", "values", "option",
                    "options", "must", "should", "required", "parameter",
                    "param", "field", "true", "false", "null", "none",
                    "tool", "name", "type", "request", "response", "api",
                }
                _candidates = [
                    q for q in _quoted
                    if q.lower() not in _SKIP and q != tool_name
                ]
                if _candidates:
                    # 去重 + 保留原序
                    seen = set()
                    found = []
                    for c in _candidates:
                        if c not in seen:
                            seen.add(c)
                            found.append(c)
                    if found:
                        logger.info(
                            "[dsh][orchestrator] enum L2 fallback: %d candidates from quotes",
                            len(found),
                        )
                        break

        if not found:
            return {}
        return {tool_name: found}

    @staticmethod
    def _detect_unavailable_from_error(result: Any) -> Optional[str]:
        """通用：判断工具调用失败是否因为"工具本身不可用"。

        返回 reason 字符串（非空 = 不可用），None = 不是工具级不可用。
        区分：
            - 工具级不可用（缺依赖 / 命令不存在 / 模块导入失败）→ 返回 reason
            - operation 级不可用（MCP server 不认识 operation）→ 返回 None（走 known_enums）
            - 参数错 / 权限错 → 返回 None
        """
        if result is None or getattr(result, "success", True):
            return None
        import re as _re
        import json as _json

        blobs = []
        err = getattr(result, "error", None)
        if err:
            blobs.append(str(err))
        payload = getattr(result, "result", None)
        if isinstance(payload, dict):
            for block in (payload.get("content") or []):
                if isinstance(block, dict) and block.get("text"):
                    blobs.append(str(block["text"]))
            try:
                blobs.append(_json.dumps(payload, ensure_ascii=False, default=str))
            except Exception:
                pass
        elif payload is not None:
            blobs.append(str(payload))

        # 工具级不可用的信号（通用，不特化具体工具名）
        _UNAVAILABLE_PATTERNS = (
            r"not installed",
            r"\u672a\u5b89\u88c5",  # 未安装
            r"no est\u00e1 instalado",
            r"not found in PATH",
            r"command not found",
            r"ModuleNotFoundError",
            r"ImportError",
            r"backend not available",
            r"service unavailable",
            r"No such file or directory.*(?:bin|exe|cmd|sh)",
        )
        pat = _re.compile("|".join(_UNAVAILABLE_PATTERNS), _re.IGNORECASE)
        for blob in blobs:
            m = pat.search(blob)
            if m:
                # 取匹配位置前后 200 字作为 reason
                start = max(0, m.start() - 100)
                end = min(len(blob), m.end() + 100)
                return blob[start:end].strip()[:300]
        return None

    @staticmethod
    def _classify_status(log: str, success: bool) -> str:
        if "⛔" in log or "❌ 工具调用被 MCP 服务器拒绝" in log:
            return "MANDATORY_NEXT"
        if "💡 MCP 服务器附带了一个可选建议" in log:
            return "OPTIONAL_HINT"
        return "OK" if success else "FAIL"

    @staticmethod
    def _read_tool_schema(meta: Any) -> tuple[Dict[str, Any], List[str]]:
        from tools.schema_utils import read_tool_schema
        return read_tool_schema(meta)

    @staticmethod
    def _format_discovery_schema_brief(meta: Any) -> str:
        from tools.schema_utils import read_tool_schema
        props, required = read_tool_schema(meta)
        required_set = set(required or [])
        lines = []
        for name, info in props.items():
            if not isinstance(info, dict):
                lines.append(f"- `{name}` (any)")
                continue
            ptype = info.get("type", "any")
            mark = "必填" if name in required_set else "可选"
            lines.append(f"- `{name}` ({ptype}, {mark})")
        return "\n".join(lines) if lines else "(该工具无参数)"

    @classmethod
    def _extract_path_from_params(cls, params: Dict[str, Any]) -> Optional[str]:
        if not isinstance(params, dict):
            return None
        for key in cls._OUTPUT_PATH_KEYS:
            v = params.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None

    async def run(
        self,
        goal: str,
        allowed_danger_levels: Optional[set] = None,
        allowed_tool_names: Optional[set] = None,
        allow_mcp_discovery: bool = True,
        workspace_paths: Optional[List[str]] = None,
        resume_state: Optional[OrchestratorState] = None,
        resume_from_step: int = 1,
        prior_messages: Optional[List[Dict[str, str]]] = None,
        session_id: Optional[str] = None,
        task_id: Optional[str] = None,
        task_type: Optional[TaskType] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        logger.info(
            "[dsh][orchestrator] run() session_id=%r, "
            "resume_state=%r, goal=%r",
            session_id,
            resume_state is not None,
            goal[:100],
        )

        try:
            from core.memory.mem0_layer import wait_until_ready
            ready = await wait_until_ready(timeout=30.0)
            logger.info("[dsh][orchestrator] mem0 ready=%r", ready)
        except Exception:
            logger.exception("wait_until_ready 失败，继续执行")

        try:
            from tools.mcp_discovery import reset_tried_servers
            reset_tried_servers()
        except Exception:
            logger.exception("failed to reset tried MCP servers")

        agent = self._agent_provider()

        raw_goal = goal
        try:
            from tools.skills.session_skills import build_skills_prompt_block
            skills_block = build_skills_prompt_block(session_id)
            if skills_block:
                goal = f"{goal}\n\n{skills_block}"
                logger.info(
                    "[dsh][skills] injected skills block (%d chars) for session=%r",
                    len(skills_block), session_id,
                )
        except Exception:
            logger.exception("[dsh][skills] 注入 skills prompt 失败，继续执行")

        def _refresh_tools() -> Dict[str, Any]:
            t = agent.list_all_tools(allowed_danger_levels=allowed_danger_levels)
            if not allow_mcp_discovery:
                t = {
                    name: meta for name, meta in t.items()
                    if name not in self._MCP_DISCOVERY_TOOLS
                }
            t = {
                name: meta for name, meta in t.items()
                if name not in self._UNAVAILABLE_TOOLS
            }
            return t

        tools = _refresh_tools()
        logger.info(
            "[dsh][orchestrator] allowed_dangers=%r, filtered tools count=%d, "
            "has write_file=%r",
            allowed_danger_levels,
            len(tools),
            "write_file" in tools,
        )

        if not tools:
            yield {"type": "error", "message": "当前模式下没有可用的工具"}
            return

        if resume_state is not None:
            state = resume_state
            if state.session_id is None:
                state.session_id = session_id
            if state.task_id is None:
                state.task_id = task_id
            start_step = max(1, resume_from_step)
            logger.info(
                "[dsh][orchestrator] resuming from step %d, history=%d entries, "
                "session_id=%r",
                start_step, len(state.history), state.session_id,
            )
        else:
            state = OrchestratorState(
                goal=goal, session_id=session_id, task_id=task_id,
                task_type=task_type or classify_task(goal),
            )
            start_step = 1

        if workspace_paths:
            state.workspace_roots = list(workspace_paths)
        elif resume_state is not None and resume_state.workspace_roots:
            state.workspace_roots = list(resume_state.workspace_roots)

        # 台账：从 goal 抽取显式约束（压缩后仍然保留）
        try:
            for _line in (raw_goal or "").splitlines():
                _s = _line.strip()
                if not _s:
                    continue
                if any(k in _s for k in (
                    "必须", "不要", "禁止", "记住", "默认", "只能", "务必",
                )):
                    state.ledger.add_constraint(_s)
        except Exception:
            logger.exception("ledger add_constraint failed")

        try:
            if not hasattr(state, "successful_tool_sequence"):
                object.__setattr__(
                    state, "successful_tool_sequence",
                    _SucceededSeqView(state),
                )
        except Exception:
            logger.exception("failed to attach successful_tool_sequence view")

        # P0-2: actual_step_index 独立于 for 循环的 step_index，
        # 每次循环开始递增，continue 后下一轮自动正确避免跳空
        # 所有 state.history 里的 "Step N:" 都用 actual_step_index
        actual_step_index = start_step - 1
        for step_index in range(start_step, self._max_steps + 1):
            actual_step_index += 1
            tools = _refresh_tools()

            if allow_mcp_discovery:
                try:
                    from tools.capability.pipeline import maybe_discover
                    from tools.mcp_discovery import _get_manager as _get_mcp_manager
                    tools = await maybe_discover(
                        goal=goal,
                        tools=tools,
                        manager=_get_mcp_manager(),
                        register_tool=agent.register_dynamic_tool,
                        unregister_tool=agent.unregister_dynamic_tool,
                        allowed_danger_levels=allowed_danger_levels,
                        state=state,
                    )
                except Exception:
                    logger.exception(
                        "[dsh][orchestrator] capability pipeline failed, "
                        "continue with current tools"
                    )

            decision = await self._decide(
                goal, state, tools, prior_messages=prior_messages,
            )

            # 压缩事件提示（L1/L2 触发时由 _decide 写入，产出 SSE 让用户可见）
            _compress_note = getattr(state, "_compression_note", None)
            if _compress_note:
                state._compression_note = None
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": f"[上下文压缩] {_compress_note}",
                }

            if (
                decision is not None
                and decision.tool_name == "__need_more_tools__"
                and not getattr(state, "_expanded_recall", False)
            ):
                logger.info(
                    "[dsh][orchestrator] LLM requested __need_more_tools__, "
                    "expanding recall"
                )
                state._expanded_recall = True
                state.add_history(
                    f"Step {actual_step_index}: 工具目录不足，扩大召回重试"
                )
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": "[扩大召回] 工具目录不足，重新召回",
                }
                decision = await self._decide(
                    goal, state, tools, prior_messages=prior_messages,
                    expand_recall=True,
                )

            if (
                decision is not None
                and decision.tool_name == "__need_more_tools__"
                and getattr(state, "_expanded_recall", False)
            ):
                logger.warning(
                    "[dsh][orchestrator] __need_more_tools__ again after "
                    "expand, force done"
                )
                state.stop_reason = StopReason.PARTIAL.value
                state.stop_detail = "当前工具集确实无法完成该任务"
                state.add_history(
                    f"Step {actual_step_index}: 工具集不足（已扩大召回仍无解），终止"
                )
                yield {
                    "type": "done",
                    "steps": step_index - 1,
                    "reason": StopReason.PARTIAL.value,
                    "detail": state.stop_detail,
                }
                return

            if decision is None:
                yield {"type": "error", "message": "编排决策失败"}
                return

            if decision.tool_name and not decision.done:
                if decision.search_plan:
                    state.last_search_plan = decision.search_plan
                decision.parameters = await self._fill_params(
                    goal, decision.tool_name, tools, state,
                    prior_messages=prior_messages,
                    raw_goal=raw_goal,
                    search_plan=decision.search_plan,
                )
                logger.info(
                    "[dsh][orchestrator] filled params for %s: %r",
                    decision.tool_name, decision.parameters,
                )
                _meta = tools.get(decision.tool_name)
                _props, _required = (
                    self._read_tool_schema(_meta) if _meta else ({}, [])
                )
                _params = decision.parameters or {}
                _missing = [
                    k for k in _required
                    if k not in _params or _params.get(k) in (None, "")
                ]
                if _missing:
                    state.add_history(
                        f"Step {actual_step_index}: {decision.tool_name} "
                        f"缺少必填参数 {_missing}，已跳过"
                    )
                    logger.warning(
                        "[dsh][orchestrator] %s missing required %r, skip step",
                        decision.tool_name, _missing,
                    )
                    yield {
                        "type": "thinking",
                        "step": step_index,
                        "thought": (
                            f"[参数缺失] {decision.tool_name} 缺 {_missing}，跳过"
                        ),
                    }
                    continue
                if decision.tool_name == "search_knowledge":
                    q = decision.parameters.get("query")
                    if q:
                        state.searched_queries.add(q)

            yield {
                "type": "thinking",
                "step": step_index,
                "thought": decision.thought,
                "log": decision.thought,
            }
            if decision.thought:
                state.last_thinking = str(decision.thought)[:1000]

            if decision.done:
                reject = self._validate_done(goal, state)
                if reject:
                    state.add_history(f"Step {actual_step_index}: {reject}")
                    yield {
                        "type": "thinking",
                        "step": step_index,
                        "thought": "[客户端校验] 拒绝 done=true",
                    }
                    continue
                state.stop_reason = StopReason.DONE.value
                state.stop_detail = ""
                yield {
                    "type": "done",
                    "steps": step_index - 1,
                    "reason": StopReason.DONE.value,
                }
                return

            tool_name = decision.tool_name
            if not tool_name:
                # P1-3: 把 LLM 原始 thought 写进 history，帮助 LLM 自我纠正
                _thought_note = f"\n  当时的推理：{decision.thought}" if decision.thought else ""
                state.add_history(f"Step {actual_step_index}: 模型未给出工具名，已忽略{_thought_note}")
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": "[决策错误] 模型未给出工具名，本步忽略",
                }
                continue

            if tool_name not in tools:
                available = ", ".join(list(tools.keys())[:10])
                hint = ""
                if tool_name in self._MCP_DISCOVERY_TOOLS:
                    hint = (
                        f"（`{tool_name}` 在当前模式下不可用——"
                        f"ask / 关闭 discovery 时不扩展外部能力。"
                        f"请从目录里选实际存在的工具："
                        f"fetch / http_get / search_knowledge 等）"
                    )
                # P1-3: 把 LLM 原始 thought 写进 history，帮助 LLM 自我纠正
                _thought_note = f"\n  当时的推理：{decision.thought}" if decision.thought else ""
                state.add_history(
                    f"Step {actual_step_index}: 尝试调用无效工具 {tool_name}，已忽略。"
                    f"{hint}可用工具（前 10 个）：{available}..."
                    f"{_thought_note}"
                )
                logger.warning(
                    "[dsh][orchestrator] unresolved tool name %r; available=%r; "
                    "is_discovery=%r",
                    tool_name, list(tools.keys()),
                    tool_name in self._MCP_DISCOVERY_TOOLS,
                )
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": (
                        f"[决策错误] 模型选择了不存在的工具 {tool_name}，已忽略。"
                        f"{hint}可用工具：{available}"
                    ),
                }
                continue

            params = decision.parameters or {}

            intercept = self._intercept_call(tool_name, params, state, tools)
            if intercept:
                state.add_history(f"Step {actual_step_index}: {intercept}")
                logger.info("[dsh][orchestrator] intercepted: %s", intercept)
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": f"[客户端拦截] {intercept}",
                }
                continue

            state.mark_attempt()
            if tool_name in self._MCP_DISCOVERY_TOOLS:
                state.discovery_count += 1

            from tools.security.gateway import (
                get_gateway, get_security_context,
            )
            from tools.security.approval import get_approval_store

            sec_ctx = get_security_context()
            sec_meta = tools.get(tool_name)
            sec_decision = (
                get_gateway().check(tool_name, params, sec_meta, sec_ctx)
                if sec_ctx is not None else None
            )

            if sec_decision is not None and not sec_decision.allowed:
                if sec_decision.needs_approval:
                    store = get_approval_store()
                    rec = store.create(
                        task_id=getattr(state, "task_id", "") or "",
                        session_id=getattr(state, "session_id", "") or "",
                        tool_name=tool_name,
                        params=params,
                    )
                    tool_call = ToolCallRequest(
                        tool_name=tool_name,
                        parameters=params,
                        confidence=1.0,
                        reasoning=decision.thought,
                        user_confirmation_needed=True,
                    )
                    yield {
                        "type": "approval_required",
                        "task_id": getattr(state, "task_id", ""),
                        "session_id": getattr(state, "session_id", ""),
                        "step": step_index,
                        "tool_call": tool_call,
                        "reason": sec_decision.reason,
                        "approval_id": rec.approval_id,
                        "state_snapshot": state.snapshot(),
                        "next_step": step_index + 1,
                    }
                    return
                state.add_history(
                    f"Step {actual_step_index}: 安全网关拒绝 {tool_name} —— {sec_decision.reason}"
                )
                yield {
                    "type": "thinking",
                    "step": step_index,
                    "thought": f"[安全网关] 拒绝 {tool_name}: {sec_decision.reason}",
                }
                continue

            tool_call = ToolCallRequest(
                tool_name=tool_name,
                parameters=params,
                confidence=1.0,
                reasoning=decision.thought,
                user_confirmation_needed=False,
            )
            yield {
                "type": "tool_start",
                "step": step_index,
                "tool_call": tool_call,
            }

            logger.info(
                "[dsh][orchestrator] executing tool: %s params=%r",
                tool_name, params,
            )

            try:
                result = await agent.execute_tool_async(tool_call)
            except Exception as error:
                logger.exception("Tool execution failed in orchestrator")
                result = ToolCallResult(
                    tool_name=tool_name,
                    success=False,
                    error=str(error),
                )

            logger.info(
                "[dsh][orchestrator] tool result: %s success=%r error=%r "
                "result_type=%s result_preview=%r",
                tool_name,
                result.success,
                result.error,
                type(result.result).__name__,
                (
                    str(result.result)[:300]
                    if result.result is not None
                    else None
                ),
            )

            def _strip_format_noise(log: str) -> str:
                if not log:
                    return ""
                lines = []
                for line in log.split("\n"):
                    s = line.strip()
                    if s.startswith("✅ 工具 [") or s.startswith("⏱️ 耗时:"):
                        continue
                    if s in ("📦 其他数据:", "📊 结构化数据:", "📄 MCP 返回:",
                            "📊 MCP 数据:", "🔧 已连接 MCP 服务器。"):
                        continue
                    lines.append(line)
                return "\n".join(lines).strip()

            log = agent.format_tool_result(result)
            status = self._classify_status(log, result.success)
            # P1-5: 失败时放宽截断到 2500，且优先保留前500+后500（头尾都看得到关键信号）
            if not result.success:
                limit_chars = 2500
            else:
                limit_chars = self._HISTORY_LIMITS.get(
                    tool_name, self._DEFAULT_HISTORY_LIMIT
                )
            log_for_history = _strip_format_noise(log)
            # P1-5: 失败时用"头+尾"截断策略，避免 traceback 关键信号被截断
            if not result.success and len(log_for_history) > limit_chars:
                _head = log_for_history[:1200]
                _tail = log_for_history[-1200:]
                log_for_history = f"{_head}\n...(中间截断)...\n{_tail}"
            state.add_history(
                f"Step {actual_step_index}: {tool_name}({params}) → {status}: "
                f"{log_for_history[:limit_chars]}"
            )

            if result.success:
                state.mark_success(tool_name, params, step_index)
                # 结构化台账：成功尝试（压缩后仍可见）
                try:
                    state.ledger.add_attempt(
                        tool_name, params_key(params), "success", actual_step_index,
                    )
                except Exception:
                    logger.exception("ledger add_attempt(success) failed")
                # 成功后清零该工具的失败预算计数（新的一轮尝试）
                _counts = getattr(state, "_tool_failure_counts", None)
                if _counts is not None and tool_name in _counts:
                    _counts[tool_name] = 0

                _is_web_tool_now = (
                    tool_name.startswith("mcp__tavily")
                    or tool_name == "fetch_url"
                    or tool_name.startswith("mcp__fetch")
                )
                if _is_web_tool_now:
                    try:
                        _buckets = self._bucket_web_results(result.result)
                        state.web_source_buckets = _buckets
                        _counts = {k: len(v) for k, v in _buckets.items()}
                        logger.info(
                            "[dsh][orchestrator] web source buckets: %r",
                            _counts,
                        )
                        _plan = getattr(state, "last_search_plan", None) or {}
                        _wanted = set(_plan.get("source_tiers") or [])
                        _missing = _wanted - set(_buckets.keys())
                        if _wanted and _missing:
                            state.add_history(
                                f"Step {actual_step_index} 搜索覆盖提示："
                                f"计划覆盖 {sorted(_wanted)}，"
                                f"实际缺少 {sorted(_missing)}"
                                f"（实际分桶：{_counts}）"
                            )
                            logger.info(
                                "[dsh][orchestrator] search plan deviation: "
                                "wanted=%r missing=%r actual=%r",
                                sorted(_wanted), sorted(_missing), _counts,
                            )
                    except Exception:
                        logger.exception("bucket web results failed")

                if tool_name in self._MCP_DISCOVERY_TOOLS:
                    try:
                        payload = result.result
                        new_tools = []
                        if isinstance(payload, dict):
                            tl = payload.get("tools") or []
                            if isinstance(tl, list):
                                new_tools = [t for t in tl if isinstance(t, str)]
                        if new_tools:
                            state.recent_discovered_tools.update(new_tools)
                            if len(state.recent_discovered_tools) > 10:
                                state.recent_discovered_tools = set(
                                    sorted(state.recent_discovered_tools)[-10:]
                                )
                            logger.info(
                                "[dsh][orchestrator] discovery registered %d tools: %r",
                                len(new_tools), new_tools,
                            )
                    except Exception:
                        logger.exception("record discovered tools failed")

                from tools.security.gateway import SecurityGateway
                # 使用升级后的参数特征判定
                if SecurityGateway.is_write_operation(tool_name, sec_meta, params):
                    # 优先从 artifacts 提取真实物理证据
                    found_artifacts = False
                    for art in getattr(result, "artifacts", []):
                        if art.path:
                            state.written_paths.add((art.path, art.size))
                            found_artifacts = True
                            try:
                                state.ledger.add_artifact(
                                    art.path, tool_name, actual_step_index,
                                )
                            except Exception:
                                logger.exception("ledger add_artifact failed")
                    
                    # 兜底：如果没有嗅探到产物，尝试从参数提取路径
                    if not found_artifacts:
                        _wp = self._extract_path_from_params(params)
                        if _wp:
                            try:
                                import os as _os
                                _size = _os.path.getsize(_wp) if _os.path.isfile(_wp) else 0
                                state.written_paths.add((_wp, _size))
                            except Exception:
                                state.written_paths.add((_wp, 0))
                            try:
                                state.ledger.add_artifact(
                                    _wp, tool_name, actual_step_index,
                                )
                            except Exception:
                                logger.exception("ledger add_artifact(fallback) failed")

                    if self._goal_needs_verification(goal):
                        verify = await self._collect_verification(goal, state, tools)
                        if verify is not None:
                            if verify.should_terminate:
                                state.stop_reason = verify.stop_reason.value
                                state.stop_detail = verify.gap
                                state.add_history(
                                    f"Step {actual_step_index} 校验："
                                    f"{verify.stop_reason.value} — {verify.gap}"
                                )
                                yield {
                                    "type": "done",
                                    "steps": step_index,
                                    "reason": verify.stop_reason.value,
                                    "detail": verify.gap,
                                }
                                return
                            if verify.gap:
                                state.add_history(
                                    f"Step {actual_step_index} 验证提示：{verify.gap}\n"
                                    f"建议：{verify.next_hint}"
                                )
                                logger.info(
                                    "[dsh][orchestrator] verification hint: %s",
                                    verify.gap[:120],
                                )
                                state._verification_hint_count += 1
                                if state._verification_hint_count >= 3:
                                    state.stop_reason = StopReason.PARTIAL.value
                                    state.stop_detail = (
                                        "已修改但未能自动验证"
                                        "（连续 3 次验证提示未响应）"
                                    )
                                    yield {
                                        "type": "done",
                                        "steps": step_index,
                                        "reason": StopReason.PARTIAL.value,
                                        "detail": state.stop_detail,
                                    }
                                    return

                if tool_name in ("knowledge_stats", "list_knowledge_sources"):
                    try:
                        payload = result.result
                        if isinstance(payload, dict):
                            files = payload.get("files") or payload.get("sources") or []
                            names = set()
                            for f in files:
                                if isinstance(f, dict) and f.get("filename"):
                                    norm = _norm_filename(f["filename"])
                                    if norm:
                                        names.add(norm)
                            if names:
                                object.__setattr__(state, "_target_files_cache", names)
                                logger.info(
                                    "[dsh][orchestrator] cached target files: %d %r",
                                    len(names), sorted(names),
                                )
                    except Exception:
                        logger.exception("cache target files failed")

                if tool_name == "search_knowledge" and isinstance(result.result, dict):
                    chunks = result.result.get("chunks", [])
                    state.grounding_chunks = len(chunks)
                    logger.info("[dsh][orchestrator] grounding evidence: %d chunks", state.grounding_chunks)

                assessment = await self._assess_result(
                    goal, tool_name, params, result, state
                )
                if assessment is not None and not assessment.sufficient:
                    gap = assessment.gap
                    hint = assessment.next_hint
                    # 台账：记录"成功但不达标"的缺口（自反馈固定位来源之一）
                    try:
                        state.ledger.add_gap(
                            getattr(assessment.gap_kind, "value", ""),
                            gap, hint, actual_step_index,
                        )
                    except Exception:
                        logger.exception("ledger add_gap failed")
                    # P2-8: 记录"成功但不达标"的工具，下一轮 shortlist 降权
                    if not assessment.should_terminate:
                        _insuff = getattr(state, "_recent_insufficient", None)
                        if _insuff is not None:
                            if tool_name not in _insuff:
                                _insuff.append(tool_name)
                            # 只保留最近 5 个，避免无限增长
                            if len(_insuff) > 5:
                                state._recent_insufficient = _insuff[-5:]
                    if tool_name in self._MCP_DISCOVERY_TOOLS:
                        cap = params.get("capability", "")
                        for kw in cap.split(","):
                            kw = kw.strip().lower()
                            if kw:
                                state.failed_capabilities.add(kw)

                    if assessment.should_terminate:
                        state.stop_reason = assessment.stop_reason.value
                        state.stop_detail = gap
                        state.add_history(
                            f"Step {actual_step_index} 终止："
                            f"{assessment.stop_reason.value} — {gap}"
                        )
                        logger.info(
                            "[dsh][orchestrator] terminate: reason=%s gap=%r",
                            assessment.stop_reason.value, gap[:120],
                        )
                        yield {
                            "type": "done",
                            "steps": step_index,
                            "reason": assessment.stop_reason.value,
                            "detail": gap,
                        }
                        return

                    assess_msg = (
                        f"⚠️ Step {actual_step_index} 结果评估：不达标。\n"
                        f"缺失：{gap}\n"
                        f"建议：{hint}\n"
                        f"**必须继续尝试，不要 done=true。**"
                    )
                    state.add_history(assess_msg)
                    logger.info(
                        "[dsh][orchestrator] result insufficient: %s",
                        assess_msg[:200],
                    )
                    yield {
                        "type": "thinking",
                        "step": step_index,
                        "thought": f"[结果评估] 不达标：{gap}",
                    }

                try:
                    from core.memory.mem0_layer import remember_tool_success
                    _meta_for_origin = tools.get(tool_name)
                    _origin = getattr(_meta_for_origin, "origin", None) or "builtin"
                    remember_tool_success(
                        session_id=state.session_id or "",
                        tool_name=tool_name,
                        params=params,
                        result=result.result,
                        origin=_origin,
                    )
                except Exception:
                    logger.exception("remember_tool_success 失败")

                if "read" in tool_name.lower():
                    try:
                        payload = result.result
                        content = None
                        if isinstance(payload, dict):
                            content = payload.get("content")
                        elif isinstance(payload, str):
                            content = payload
                        if content:
                            state.last_read_content = str(content)
                            state.last_read_path = (
                                params.get("file_path")
                                or params.get("path")
                                or params.get("directory")
                            )
                            logger.info(
                                "[dsh][orchestrator] cached read content: "
                                "path=%r len=%d",
                                state.last_read_path,
                                len(state.last_read_content),
                            )
                    except Exception:
                        logger.exception("记录读取内容失败")
            else:
                state.mark_failure(tool_name, params, result.error or "")
                # 台账：失败尝试（压缩后仍保留失败原因）
                try:
                    state.ledger.add_attempt(
                        tool_name, params_key(params), "failure",
                        actual_step_index, result.error or "",
                    )
                except Exception:
                    logger.exception("ledger add_attempt(failure) failed")
                _fk = (tool_name, params_key(params))
                state._consecutive_failures[_fk] = (
                    state._consecutive_failures.get(_fk, 0) + 1
                )
                # 按工具名累计失败次数（忽略参数变化），供 _intercept_call 失败预算拦截
                _counts = getattr(state, "_tool_failure_counts", None)
                if _counts is None:
                    _counts = {}
                    state._tool_failure_counts = _counts
                _counts[tool_name] = _counts.get(tool_name, 0) + 1
                if _counts[tool_name] >= 3:
                    logger.warning(
                        "[dsh][orchestrator] 工具 %s 已失败 %d 次，下次调用将被拦截",
                        tool_name, _counts[tool_name],
                    )

            # 通用：从错误里提取合法枚举，回填 state.known_enums
            # ── L1: 正则匹配常见格式 / L2: 通用引号 fallback ──
            try:
                _enum_map = self._extract_enum_from_error(result)
                if _enum_map:
                    for _tn, _vals in _enum_map.items():
                        state.known_enums[_tn] = _vals
                        logger.info(
                            "[dsh][orchestrator] learned %d enum values for %s from error: %r",
                            len(_vals), _tn, _vals[:10],
                        )
                        # 同时写一条加粗提醒进 history，让 LLM 下一步就能看到
                        _vals_str = ", ".join(f"'{v}'" for v in _vals[:6])
                        _more = "" if len(_vals) <= 6 else f" ...（共 {len(_vals)} 个）"
                        state.add_history(
                            f"📘 从错误中学习：工具 `{_tn}` 的参数枚举合法值 = "
                            f"[{_vals_str}{_more}]"
                        )
            except Exception:
                logger.exception("[dsh][orchestrator] extract enum from error failed")

            # ── L3: 枚举提取全部失败 → 推断错误类型，给 LLM 明确提示 ──
            # 避免 LLM 读不懂原始错误 JSON，不知道该改参数还是换工具
            try:
                if result is not None and not getattr(result, "success", True):
                    _l3_enum = self._extract_enum_from_error(result)
                    if not _l3_enum:
                        _err_text = (
                            str(getattr(result, "error", "") or "")
                            .lower()
                        )
                        _hint = None
                        if any(k in _err_text for k in (
                            "invalid", "must be", "should be", "not a valid",
                        )):
                            _hint = (
                                "⚠️ 参数值非法！错误里说参数枚举不合法——"
                                "**换一个参数值重试**，不要重复同样的调用。"
                            )
                        elif any(k in _err_text for k in (
                            "required", "missing", "缺少", "必填",
                        )):
                            _hint = (
                                "⚠️ 缺少必填参数！补充必要的参数后重试。"
                            )
                        elif any(k in _err_text for k in (
                            "auth", "unauthorized", "forbidden", "permission",
                            "api key", "credential",
                        )):
                            _hint = (
                                "🔐 权限/鉴权失败！这不是参数能解决的问题——"
                                "换一个不需要鉴权的工具，或直接 done=true "
                                "向用户说明权限受限。"
                            )
                        elif any(k in _err_text for k in (
                            "timeout", "timed out", "connect", "connection",
                        )):
                            _hint = (
                                "⏱️ 网络/超时错误！重试一次，或换一个同类工具。"
                            )
                        if _hint:
                            state.add_history(_hint)
            except Exception:
                logger.exception("[dsh][orchestrator] L3 error hint failed")

            # 通用：检测工具级不可用（缺依赖 / 命令不存在），回填 state.unavailable_tools
            try:
                _unavail_reason = self._detect_unavailable_from_error(result)
                if _unavail_reason:
                    _tn = getattr(result, "tool_name", None)
                    if _tn:
                        state.unavailable_tools[_tn] = _unavail_reason
                        logger.warning(
                            "[dsh][orchestrator] tool %s auto-marked unavailable: %s",
                            _tn, _unavail_reason[:100],
                        )
            except Exception:
                logger.exception("[dsh][orchestrator] detect unavailable failed")

            yield {
                "type": "tool_result",
                "step": step_index,
                "tool_call": tool_call,
                "result": result,
                "log": log,
            }

        state.stop_reason = StopReason.MAX_STEPS.value
        state.stop_detail = f"已达最大步数 {self._max_steps}"
        yield {
            "type": "max_steps",
            "steps": self._max_steps,
            "reason": StopReason.MAX_STEPS.value,
        }
