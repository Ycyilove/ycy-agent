"""通用完成审计：从 goal 抽取 requirements，对照 state 证据判定。

设计原则（对齐 Codex 的 completion audit）：
    - 不区分 task_type。任何任务都走同一套"要求 → 证据"映射。
    - requirements 抽取对任何任务一视同仁。
    - 证据来自 state 的通用字段（read_paths / written_paths /
      verification_evidence / succeeded_tool_names），不按任务类型分支。
    - 规则优先，规则判不了再交给 LLM（当前版本保守：未解决视为未满足）。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .task_types import GapKind


# ─────────────────────────────────────────────────────────────
# 数据结构
# ─────────────────────────────────────────────────────────────

@dataclass
class Requirement:
    id: str
    text: str
    kind: str                       # read | modify | verify | fetch | answer
    evidence_hint: str = ""
    satisfied: bool = False
    evidence: str = ""


@dataclass
class AuditResult:
    satisfied: bool
    requirements: List[Requirement] = field(default_factory=list)
    gap: str = ""
    gap_kind: GapKind = GapKind.NONE
    next_hint: str = ""


# ─────────────────────────────────────────────────────────────
# 要求抽取
# ─────────────────────────────────────────────────────────────

# kind 判定：按优先级匹配，命中即定
_KIND_RULES = (
    ("verify", re.compile(
        r"(测试|tests?\b|验证|确保.{0,6}通过|make.{0,6}pass|run.{0,6}test|检查.{0,6}通过)",
        re.I,
    )),
    ("modify", re.compile(
        r"(修复|修改|改正|更正|补充|补齐|增加|添加|编辑|写入|写一|重写|重构|"
        r"移动|重命名|删除|移除|复制|拷贝|整理|合并|拆分|转换|生成|导出|保存|"
        r"fix|repair|patch|correct|edit|modify|write|rewrite|refactor|"
        r"move|rename|delete|remove|copy|merge|split|convert|generate|export|save)",
        re.I,
    )),
    ("fetch", re.compile(
        r"(搜索|检索|查找|查一下|查询|查下|搜一下|抓取|下载|"
        r"网页|网站|网址|链接|新闻|最新|实时|"
        r"search|fetch|crawl|scrape|download|web|url|link|news|latest)",
        re.I,
    )),
    # read 收紧（2026-12-07）：
    #   原规则含"看看/查看/是什么/有哪些/多少/统计/计算"等泛化词，
    #   把"看看系统性能""天气怎么样"这类信息查询也判成 read，
    #   进而要求 read_paths 证据 → 工具成功后仍判不达标 → 错误引导到外部搜索。
    #   新规则：只有明确指向文件/文档/内容读取才算 read；
    #   泛化信息查询落到 answer（已有 any_success 兜底，工具成功即满足）。
    ("read", re.compile(
        r"(读取(文件|文档|内容|文本)?|读出|打开文件|打开文档|"
        r"读取.{0,8}(文件|文档|pdf|docx|xlsx|txt|csv)|"
        r"文件内容|文档内容|讲了什么|内容是什么|列出(文件|目录)|"
        r"read(_file|_text|_csv|_excel|_pdf|_docx)?\b|view_file|open_file)",
        re.I,
    )),
)

# 子目标切分：按换行、分号、编号列表、并列/转折连接词拆。
# 连接词前后常是不同动作（"修复…并确保 tests 通过" → modify + verify），
# 不拆会导致整句被单一 kind 规则吃掉。
_SUBGOAL_SPLIT = re.compile(
    r"[\n;；]"
    r"|(?:^|\s)(?:\d+[.、)）]|[-*•])"
    # 并列/转折连接词：避免误拆"合并/并列/并发/并行/并非"
    r"|，\s*(?:并且|并确保|并要|并需|同时|然后|之后|随后|再|以及)"
    r"|。\s*(?:并且|并确保|同时|然后|之后)"
    r"|(?:,|\s)+(?:and|then|after that)\s+",
    re.I,
)
# 过短的片段不当子目标（避免"请" "帮忙" 被拆出来）
_MIN_SUBGOAL_LEN = 4


def _split_subgoals(goal: str) -> List[str]:
    if not goal:
        return []
    parts = _SUBGOAL_SPLIT.split(goal)
    out = []
    for p in parts:
        p = (p or "").strip()
        if len(p) >= _MIN_SUBGOAL_LEN:
            out.append(p)
    return out or [goal.strip()]


def _classify_kind(text: str) -> str:
    for kind, pat in _KIND_RULES:
        if pat.search(text):
            return kind
    return "answer"


def _classify_kinds_multi(text: str) -> List[str]:
    """一个子目标可能同时命中多个 kind（如"修复…并确保 tests 通过"）。

    返回命中的 kind 列表（按 _KIND_RULES 顺序）；无命中返回 ["answer"]。
    """
    hits = [kind for kind, pat in _KIND_RULES if pat.search(text)]
    return hits or ["answer"]


def extract_requirements(goal: str) -> List[Requirement]:
    """从 goal 抽取要求。通用：任何任务都走这里。

    每个子目标可产出多个 Requirement（多 kind 命中），去重后返回。
    """
    reqs: List[Requirement] = []
    seen: set = set()
    for sg in _split_subgoals(goal):
        sg = sg.strip()
        if not sg:
            continue
        for kind in _classify_kinds_multi(sg):
            key = (kind, sg)
            if key in seen:
                continue
            seen.add(key)
            hint = {
                "read": "read 类工具成功 + 目标文件在 read_paths 里",
                "fetch": "search/fetch 类工具成功",
                "modify": "写类工具成功 + 目标文件在 written_paths 里",
                "verify": "验证类工具成功且输出为通过",
                "answer": "已有足够信息可直接回答",
            }.get(kind, "")
            reqs.append(Requirement(
                id=f"r{len(reqs)}", text=sg, kind=kind, evidence_hint=hint,
            ))
    return reqs


# ─────────────────────────────────────────────────────────────
# 多文档覆盖（从 core.py 迁入，供 read 类要求使用）
# ─────────────────────────────────────────────────────────────

_MULTI_HINTS = (
    "这些文档", "所有文档", "各个文档", "每个文档",
    "几个文档", "多少文档", "分别", "盘点", "速览", "概览",
)


def _norm_filename(name: str) -> str:
    if not isinstance(name, str):
        return ""
    return os.path.basename(name.replace("\\", "/").strip())


def extract_target_files(goal: str, state: Any) -> set:
    if not any(h in (goal or "") for h in _MULTI_HINTS):
        return set()
    target = getattr(state, "_target_files_cache", None) if state else None
    if target:
        return {_norm_filename(f) for f in target if f}
    return set()


# ─────────────────────────────────────────────────────────────
# 证据采集
# ─────────────────────────────────────────────────────────────

_FETCH_TOOL_HINTS = (
    "fetch", "http_get", "fetch_json", "search", "crawl", "tavily",
)

def _is_fetch_tool(name: str) -> bool:
    low = (name or "").lower()
    return any(h in low for h in _FETCH_TOOL_HINTS)


def _artifact_is_valid(art_tuple: Any) -> bool:
    """硬校验：路径存在且大小 > 0。
    
    ⚠️ 严格模式：必须传入 (path, size) 元组。不接受裸字符串。
    """
    if not isinstance(art_tuple, tuple) or len(art_tuple) < 2:
        return False
    path, size = art_tuple
    return bool(path) and size > 0


def collect_evidence(state: Any) -> Dict[str, Any]:
    succeeded = dict(getattr(state, "succeeded_tool_names", {}) or {})
    fetch_tools = {n for n in succeeded if _is_fetch_tool(n)}
    return {
        "history": list(getattr(state, "history", []) or []),
        "succeeded_tools": succeeded,
        "grounding_chunks": getattr(state, "grounding_chunks", 0),
        "failed_calls": dict(getattr(state, "failed_calls", {}) or {}),
        "read_paths": set(getattr(state, "read_paths", set()) or set()),
        "written_paths": set(getattr(state, "written_paths", set()) or set()),
        "verification": getattr(state, "verification_evidence", None),
        "fetch_tools_succeeded": fetch_tools,
    }


# ─────────────────────────────────────────────────────────────
# 审计主逻辑
# ─────────────────────────────────────────────────────────────

_KIND_TO_GAP = {
    "read": GapKind.MISSING_CONTENT,
    "fetch": GapKind.MISSING_CONTENT,
    "modify": GapKind.MISSING_ACTION,
    "verify": GapKind.MISSING_VERIFICATION,
    "answer": GapKind.MISSING_CONTENT,
}

_KIND_TO_HINT = {
    "read": "**下一步：读取/检索缺失内容**（read_text_file / search_content / search_knowledge 等）",
    "fetch": "**下一步：调用搜索/抓取工具获取外部信息**",
    "modify": "**下一步：执行写/改操作**（write_file / edit_file 等）",
    "verify": "**下一步：运行验证**（run_tests / 检查类工具）",
    "answer": "**下一步：补充信息或直接回答**",
}

# ── run_audit 里 missing 排序 ──
_GAP_PRIORITY = {"modify": 0, "read": 1, "fetch": 1, "verify": 2, "answer": 3}

def run_audit(
    goal: str,
    state: Any,
    evidence: Optional[Dict[str, Any]] = None,
) -> AuditResult:
    """逐条要求对照证据。规则优先；未解决的要求视为未满足。"""
    if evidence is None:
        evidence = collect_evidence(state)

    reqs = extract_requirements(goal)
    if not reqs:
        return AuditResult(satisfied=True, requirements=[])

    # 证据类工具成功是否为空：用于 answer 类兜底
    any_success = bool(evidence["succeeded_tools"])

    # ── 规则层 ──
    for r in reqs:
        if r.kind == "modify":
            valid_written = [
                a for a in evidence["written_paths"]
                if _artifact_is_valid(a)
            ]
            if valid_written:
                r.satisfied = True
                r.evidence = f"物理证据：已成功生成有效文件 {valid_written[:3]}"
            else:
                r.evidence = "写操作未产生有效文件（可能为空文件或执行失败）"

        elif r.kind == "read":
            target = extract_target_files(goal, state)
            if target:
                covered = {_norm_filename(p) for p in evidence["read_paths"]}
                missing = target - covered
                r.satisfied = not missing
                r.evidence = (
                    f"read {len(covered)}/{len(target)}; "
                    f"missing={sorted(missing)}"
                )
            elif evidence["read_paths"]:
                r.satisfied = True
                r.evidence = f"read: {sorted(evidence['read_paths'])}"

        elif r.kind == "fetch":
            if evidence["fetch_tools_succeeded"]:
                r.satisfied = True
                r.evidence = (
                    f"fetch tools: {sorted(evidence['fetch_tools_succeeded'])}"
                )

        elif r.kind == "verify":
            v = evidence["verification"]
            if isinstance(v, dict):
                r.satisfied = bool(v.get("success"))
                r.evidence = str(v)[:200]

        elif r.kind == "answer":
            grounding = evidence.get("grounding_chunks", 0)
            if grounding > 0:
                r.satisfied = True
                r.evidence = f"知识库召回 {grounding} 个片段"
            elif evidence["read_paths"]:
                r.satisfied = True
                r.evidence = "本地文件读取"
            elif any_success:
                r.satisfied = True
                r.evidence = "普通工具调用成功"

    missing = [r for r in reqs if not r.satisfied]
    if not missing:
        return AuditResult(satisfied=True, requirements=reqs)
    missing.sort(key=lambda r: _GAP_PRIORITY.get(r.kind, 9))
    first = missing[0]

    # 优先用 r.evidence（更精确的诊断），没有才退回通用模板
    _gap_text = first.evidence if first.evidence else (
        f"要求「{first.text}」尚无证据（期望：{first.evidence_hint or first.kind}）"
    )

    return AuditResult(
        satisfied=False,
        requirements=reqs,
        gap=_gap_text,
        gap_kind=_KIND_TO_GAP.get(first.kind, GapKind.NONE),
        next_hint=_KIND_TO_HINT.get(first.kind, ""),
    )


_WRITE_TOOL_HINTS = ("write", "edit", "create", "mkdir", "rename", "move",
                     "delete", "remove", "save", "patch", "update")


def _looks_like_write_tool(name: str) -> bool:
    low = (name or "").lower()
    return any(h in low for h in _WRITE_TOOL_HINTS)