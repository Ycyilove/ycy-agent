"""Orchestrator session state（B11-1 搬到 core/task/）。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .task_types import TaskType


def params_key(params: Any) -> str:
    """把参数字典变成稳定的 key。"""
    if not params:
        return "{}"
    try:
        return json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(params)


@dataclass
class WorkingLedger:
    """结构化工作记忆（2026-12-09）。

    存在的意义：上下文压缩/溢出时，state.history 的叙述文本会被裁剪，
    但"已产出什么、哪些工具失败过、还缺什么"这些关键事实不能丢。
    本台账与 history 解耦，压缩时直接 render 成 compact block 重新注入。
    """

    constraints: List[str] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    open_gaps: List[Dict[str, Any]] = field(default_factory=list)
    verification: Optional[dict] = None

    # ── 写入 ──
    def add_constraint(self, text: str) -> None:
        t = (text or "").strip()
        if t and t not in self.constraints:
            self.constraints.append(t[:200])
            self.constraints = self.constraints[-8:]

    def add_attempt(
        self, tool: str, key: str, status: str, step: int, error: str = "",
    ) -> None:
        rec = {
            "step": int(step or 0),
            "tool": str(tool or ""),
            "key": str(key or "")[:120],
            "status": str(status or ""),
            "error": str(error or "")[:200],
        }
        self.attempts.append(rec)
        self.attempts = self.attempts[-30:]

    def add_artifact(self, path: str, tool: str = "", step: int = 0) -> None:
        p = (path or "").strip()
        if not p:
            return
        for item in self.artifacts:
            if item.get("path") == p:
                item["tool"] = tool or item.get("tool", "")
                item["step"] = step or item.get("step", 0)
                return
        self.artifacts.append(
            {"path": p[:300], "tool": tool or "", "step": int(step or 0)}
        )
        self.artifacts = self.artifacts[-20:]

    def add_gap(self, kind: str, gap: str, hint: str = "", step: int = 0) -> None:
        g = (gap or "").strip()
        if not g:
            return
        for item in self.open_gaps:
            if item.get("gap") == g:
                item["hint"] = hint or item.get("hint", "")
                return
        self.open_gaps.append({
            "kind": str(kind or ""),
            "gap": g[:200],
            "hint": (hint or "")[:200],
            "step": int(step or 0),
        })
        self.open_gaps = self.open_gaps[-5:]

    def set_verification(self, evidence: Optional[dict]) -> None:
        self.verification = evidence

    # ── 渲染 ──
    def render(self, goal: str = "", max_chars: int = 1600) -> str:
        if not any((
            self.constraints, self.artifacts, self.attempts,
            self.open_gaps, self.verification,
        )) and not goal:
            return ""
        lines: List[str] = ["## 工作记忆（结构化，压缩后仍保留）"]
        if goal:
            lines.append(f"- 目标：{goal.strip()[:300]}")
        if self.constraints:
            lines.append("- 约束：" + "；".join(self.constraints[:5]))

        if self.artifacts:
            items = [
                f"{a.get('path')}（{a.get('tool') or '?'}"
                f"@{a.get('step') or '?'}）"
                for a in self.artifacts[-8:]
            ]
            lines.append("- 已产出：" + "；".join(items))

        if self.attempts:
            ok: Dict[str, int] = {}
            for a in self.attempts:
                if a.get("status") == "success":
                    ok[a["tool"]] = ok.get(a["tool"], 0) + 1
            if ok:
                lines.append(
                    "- 已成功：" + ", ".join(f"{k}×{v}" for k, v in ok.items())
                )
            bad = [a for a in self.attempts if a.get("status") != "success"][-5:]
            if bad:
                lines.append(
                    "- 最近失败/不达标："
                    + "；".join(
                        f"{a['tool']} → {a.get('error') or a.get('status')}"
                        for a in bad
                    )
                )

        if self.open_gaps:
            lines.append(
                "- 待补缺口："
                + "；".join(
                    f"[{g.get('kind')}] {g.get('gap')}"
                    + (f" → {g.get('hint')}" if g.get("hint") else "")
                    for g in self.open_gaps
                )
            )

        if isinstance(self.verification, dict):
            ok = bool(self.verification.get("success"))
            lines.append(
                f"- 验证：{self.verification.get('tool', '?')} → "
                f"{'通过' if ok else '未通过'}"
            )
        text = "\n".join(lines)
        return text[:max_chars]

    # ── 序列化 ──
    def to_dict(self) -> dict:
        return {
            "constraints": list(self.constraints),
            "artifacts": list(self.artifacts),
            "attempts": list(self.attempts),
            "open_gaps": list(self.open_gaps),
            "verification": self.verification,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "WorkingLedger":
        if not isinstance(raw, dict):
            return cls()
        return cls(
            constraints=[str(x)[:200] for x in (raw.get("constraints") or [])][-8:],
            artifacts=[
                x for x in (raw.get("artifacts") or []) if isinstance(x, dict)
            ][-20:],
            attempts=[
                x for x in (raw.get("attempts") or []) if isinstance(x, dict)
            ][-30:],
            open_gaps=[
                x for x in (raw.get("open_gaps") or []) if isinstance(x, dict)
            ][-5:],
            verification=raw.get("verification"),
        )


@dataclass
class OrchestratorState:
    """多步编排的会话状态，跨步骤传递。"""
    goal: str = ""
    session_id: Optional[str] = None
    task_id: Optional[str] = None
    history: List[str] = field(default_factory=list)

    successful_calls: Dict[Tuple[str, str], int] = field(default_factory=dict)
    failed_calls: Dict[Tuple[str, str], str] = field(default_factory=dict)
    succeeded_tool_names: Dict[str, int] = field(default_factory=dict)

    last_successful_call_key: Optional[Tuple[str, str]] = None

    total_attempts: int = 0

    # 最近一次成功读取的文件内容，供 _fill_params 使用
    last_read_content: Optional[str] = None
    last_read_path: Optional[str] = None

    # 上一步的 thinking 摘要（短上下文下保留"计划"）
    last_thinking: Optional[str] = None

    # ── 通用证据（供 audit 用，不按 task_type） ──
    read_paths: set = field(default_factory=set)
    written_paths: set = field(default_factory=set)
    verification_evidence: Optional[dict] = None
    grounding_chunks: int = 0

    # 模型声明的最近一次搜索覆盖计划
    # {"source_tiers": [...], "breadth": "...", "queries": [...]}
    last_search_plan: Optional[dict] = None

    # 最近一次 web 工具返回按来源类型分桶的结果
    # {"official": [...], "news": [...], "forum": [...], ...}
    web_source_buckets: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)

    # 最近 discovery 注册的工具名（供 _decide 补进候选，最多 10 个）
    recent_discovered_tools: set = field(default_factory=set)

    # 连续失败计数（key = (tool_name, params_key) → count）
    _consecutive_failures: dict = field(default_factory=dict)

    # 按工具名累计的失败次数（忽略参数变化），供 _intercept_call 失败预算拦截
    # P0-1: 显式字段化 + 进 snapshot，审批续跑后不丢失
    _tool_failure_counts: Dict[str, int] = field(default_factory=dict)

    # 连续收到 verification hint 但未响应的次数
    _verification_hint_count: int = 0

    # P1-4: 标记上一步是否由 _fallback_decide（LLM 超时）规则选工具
    # 供 _decide prompt 加警告提醒 LLM 重新审视
    _fallback_applied: Optional[str] = None

    # P2-8: 最近成功调用但 assess 说不达标（最多保留 5 个）
    # 下一轮 _select_shortlist 时用 weight_overrides 降权
    _recent_insufficient: List[str] = field(default_factory=list)

    # 按时间顺序记录成功调用的工具名
    successful_tool_sequence: List[str] = field(default_factory=list)

    failed_capabilities: set = field(default_factory=set)
    discovery_count: int = 0

    covered_documents: set = field(default_factory=set)
    searched_queries: set = field(default_factory=set)
    workspace_roots: Optional[List[str]] = None

    # 通用：从运行时错误回填的合法枚举值（如 MCP server 的 Disponibles 列表）
    # {tool_name: [合法值, ...]}，用于 _fill_params 拼 prompt 时告知 LLM
    known_enums: Dict[str, List[str]] = field(default_factory=dict)

    # 通用：自动发现的不可用工具（{tool_name: reason}）
    # 工具调用失败且错误表明"工具本身不可用"时回填，_decide / _fill_params 不再推荐
    unavailable_tools: Dict[str, str] = field(default_factory=dict)

    task_type: TaskType = TaskType.INFO_QUERY

    stop_reason: Optional[str] = None
    stop_detail: str = ""

    # 是否已扩展召回（防止 __need_more_tools__ 无限重试）
    _expanded_recall: bool = False

    # 结构化工作记忆（压缩时用于重建上下文，与 history 解耦）
    ledger: WorkingLedger = field(default_factory=WorkingLedger)

    # L2 语义摘要缓存（对早期历史的一次性摘要）
    history_summary: Optional[str] = None

    # 最近一次压缩事件（供 run 循环产出 SSE 提示后清空）
    _compression_note: Optional[str] = None
    
    def add_history(self, entry: str) -> None:
        self.history.append(entry)

    def mark_attempt(self) -> None:
        self.total_attempts += 1

    def mark_success(
        self,
        tool_name: str,
        params: Any,
        step_index: int,
    ) -> None:
        key = (tool_name, params_key(params))
        self.successful_calls[key] = step_index
        if tool_name not in self.succeeded_tool_names:
            self.succeeded_tool_names[tool_name] = step_index
        self.last_successful_call_key = key
        self.successful_tool_sequence.append(tool_name)

    def mark_failure(self, tool_name: str, params: Any, error: str) -> None:
        key = (tool_name, params_key(params))
        if key not in self.failed_calls:
            self.failed_calls[key] = (error or "")[:500]

    def has_succeeded(self, tool_name: str, params: Any) -> bool:
        return (tool_name, params_key(params)) in self.successful_calls

    def has_failed(self, tool_name: str, params: Any) -> bool:
        return (tool_name, params_key(params)) in self.failed_calls

    def last_error_for(self, tool_name: str, params: Any) -> Optional[str]:
        return self.failed_calls.get((tool_name, params_key(params)))

    def describe_recent_attempts(self, max_items: int = 5) -> str:
        """给 LLM 展示的"最近已尝试"摘要。

        快照恢复后 successful_calls 的 value 可能是 str（JSON 往返丢失类型），
        排序前统一转 int，转不了的跳过，避免 TypeError 把整个任务打挂。
        """
        items = []

        def _as_int(v: Any) -> Optional[int]:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        # ── 成功调用：按 step 编号排序 ──
        success_pairs = []
        for key, step in self.successful_calls.items():
            step_int = _as_int(step)
            if step_int is None:
                continue
            success_pairs.append((key, step_int))
        success_pairs.sort(key=lambda kv: kv[1])
        for key, step in success_pairs[-max_items:]:
            items.append(f"  ✅ Step {step}: {key[0]}({key[1][:60]})")

        # ── 失败调用：保持原顺序（failed_calls 无 step 编号） ──
        for key, err in list(self.failed_calls.items())[-max_items:]:
            items.append(f"  ❌ {key[0]}({key[1][:60]}) → {err[:80]}")

        return "\n".join(items) if items else "  (无)"

    # ── 快照 / 恢复（用于审批后的 orchestrator 续跑） ──

    def snapshot(self) -> dict:
        return {
            "_snapshot_version": 3,
            "goal": self.goal,
            "session_id": self.session_id,
            "task_id": self.task_id,
            "history": list(self.history),
            "successful_calls": dict(self.successful_calls),
            "failed_calls": dict(self.failed_calls),
            "succeeded_tool_names": dict(self.succeeded_tool_names),
            "last_successful_call_key": self.last_successful_call_key,
            "total_attempts": self.total_attempts,
            "last_read_content": self.last_read_content,
            "last_read_path": self.last_read_path,
            "last_thinking": self.last_thinking,
            "read_paths": list(self.read_paths),
            "written_paths": list(self.written_paths),
            "grounding_chunks": self.grounding_chunks,
            "verification_evidence": self.verification_evidence,
            "last_search_plan": self.last_search_plan,
            "web_source_buckets": {
                k: list(v) for k, v in self.web_source_buckets.items()
            },
            "recent_discovered_tools": list(self.recent_discovered_tools),
            "successful_tool_sequence": list(self.successful_tool_sequence),
            "covered_documents": list(self.covered_documents),
            "searched_queries": list(self.searched_queries),
            "workspace_roots": list(self.workspace_roots) if self.workspace_roots else None,
            "known_enums": {
                str(k): list(v) for k, v in (self.known_enums or {}).items()
            },
            "unavailable_tools": dict(self.unavailable_tools or {}),
            "task_type": self.task_type.value
            if isinstance(self.task_type, TaskType)
            else str(self.task_type),
            "stop_reason": self.stop_reason,
            "stop_detail": self.stop_detail,
            # P0-1: 失败计数持久化，审批续跑后不丢失
            "_tool_failure_counts": dict(self._tool_failure_counts or {}),
            "_consecutive_failures": {
                f"{k[0]}|{k[1]}": v
                for k, v in (self._consecutive_failures or {}).items()
            },
            # P1-4: fallback 标记持久化
            "_fallback_applied": self._fallback_applied,
            "_verification_hint_count": self._verification_hint_count,
            # P2-8: assess insufficient 记录持久化
            "_recent_insufficient": list(self._recent_insufficient or []),
            # 2026-12-09: 补齐此前遗漏的运行时字段
            "failed_capabilities": list(self.failed_capabilities or []),
            "discovery_count": self.discovery_count,
            "_expanded_recall": self._expanded_recall,
            # 结构化工作记忆 + 摘要缓存（压缩后恢复用）
            "ledger": self.ledger.to_dict(),
            "history_summary": self.history_summary,
        }

    @classmethod
    def from_snapshot(cls, snap: dict) -> "OrchestratorState":
        st = cls(
            goal=snap.get("goal", ""),
            session_id=snap.get("session_id"),
            task_id=snap.get("task_id"),
        )
        st.history = list(snap.get("history", []))
        # ── 重建 successful_calls 的 key ──
        # 正常路径：key 是 tuple(tool_name, params_json)，value 是 int。
        # 但快照经过 JSON 往返后可能出现三种形态：
        #   1. key 是 list（JSON 数组）→ 转 tuple
        #   2. key 是 "(tool_name, params_json)" 字符串 → ast.literal_eval 转 tuple
        #   3. key 是其他 str（无法解析）→ 原样保留，下游会跳过
        def _parse_call_key(k: Any) -> Any:
            if isinstance(k, list) and len(k) == 2:
                return (k[0], k[1])
            if isinstance(k, str) and k.startswith("(") and k.endswith(")"):
                try:
                    import ast
                    parsed = ast.literal_eval(k)
                    if isinstance(parsed, tuple) and len(parsed) == 2:
                        return parsed
                except (ValueError, SyntaxError):
                    pass
            return k

        raw_successful = snap.get("successful_calls", {}) or {}
        st.successful_calls = {}
        for k, v in raw_successful.items():
            parsed_key = _parse_call_key(k)
            # value 统一转 int；转不了保留原值（下游 describe_recent_attempts
            # 的 _as_int 会兜底跳过，不会崩）
            try:
                parsed_value: Any = int(v)
            except (TypeError, ValueError):
                parsed_value = v
            st.successful_calls[parsed_key] = parsed_value
        st.failed_calls = dict(snap.get("failed_calls", {}))
        st.succeeded_tool_names = dict(snap.get("succeeded_tool_names", {}))
        st.last_successful_call_key = snap.get("last_successful_call_key")
        st.total_attempts = snap.get("total_attempts", 0)
        st.last_read_content = snap.get("last_read_content")
        st.last_read_path = snap.get("last_read_path")
        st.last_thinking = snap.get("last_thinking")
        st.read_paths = set(snap.get("read_paths", []))
        st.written_paths = set(snap.get("written_paths", []))
        st.grounding_chunks = snap.get("grounding_chunks", 0)
        st.verification_evidence = snap.get("verification_evidence")
        st.last_search_plan = snap.get("last_search_plan")
        st.web_source_buckets = {
            k: list(v)
            for k, v in (snap.get("web_source_buckets") or {}).items()
        }
        st.recent_discovered_tools = set(snap.get("recent_discovered_tools", []))
        st.successful_tool_sequence = list(
            snap.get("successful_tool_sequence", [])
        )
        st.covered_documents = set(snap.get("covered_documents", []))
        st.searched_queries = set(snap.get("searched_queries", []))
        st.workspace_roots = snap.get("workspace_roots")
        st.known_enums = {
            str(k): list(v)
            for k, v in (snap.get("known_enums") or {}).items()
        }
        st.unavailable_tools = dict(snap.get("unavailable_tools") or {})
        raw_tt = snap.get("task_type", "info_query")
        try:
            st.task_type = TaskType(raw_tt)
        except ValueError:
            st.task_type = TaskType.INFO_QUERY
        st.stop_reason = snap.get("stop_reason")
        st.stop_detail = snap.get("stop_detail", "")
        # P0-1: 恢复失败计数（审批续跑后不丢失）
        st._tool_failure_counts = dict(snap.get("_tool_failure_counts") or {})
        raw_conv = snap.get("_consecutive_failures") or {}
        restored_conv = {}
        for _k, _v in raw_conv.items():
            # snapshot 里 key 被序列化成 "tool_name|params_json"，恢复为 tuple
            if isinstance(_k, str) and "|" in _k:
                _tn, _pk = _k.split("|", 1)
                restored_conv[(_tn, _pk)] = _v
        st._consecutive_failures = restored_conv
        # P1-4: 恢复 fallback 标记
        st._fallback_applied = snap.get("_fallback_applied")
        st._verification_hint_count = int(snap.get("_verification_hint_count") or 0)
        # P2-8: 恢复 assess insufficient 记录
        st._recent_insufficient = list(snap.get("_recent_insufficient") or [])
        # 2026-12-09: 恢复补齐的运行时字段（旧快照缺字段时用默认值）
        st.failed_capabilities = set(snap.get("failed_capabilities") or [])
        st.discovery_count = int(snap.get("discovery_count") or 0)
        st._expanded_recall = bool(snap.get("_expanded_recall", False))
        # 结构化工作记忆 + 摘要缓存
        st.ledger = WorkingLedger.from_dict(snap.get("ledger"))
        st.history_summary = snap.get("history_summary")
        return st
