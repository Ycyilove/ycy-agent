"""上下文治理：统一 token 记账 + 分区预算 + 反馈固定位。

设计目标（2026-12-09）：
    - 上下文溢出时不再"整段丢弃历史"，而是按优先级保留：
        1) pinned（反馈/约束，永不裁剪）
        2) 结构化工作记忆（WorkingLedger）
        3) 最近步骤原文
        4) 工具目录
        5) 更早的历史/对话（可裁剪）
    - 三阶段（_decide / _fill_params / answer）共用同一套预算算法。

溢出阶梯（由调用方按级别选择，本模块提供工具）：
    L0 无损：工具结果逐条截断（写入期，已有）
    L1 重建：ledger + pins + recent N（确定性，零 LLM 成本）
    L2 摘要：对早期历史做一次 LLM 摘要（调用方实现，结果缓存）
    L3 丢弃低价值叙述（只保留 recent）
    L4 缩减工具目录
    L5 仍超 → 调用方如实告知用户
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from infra.token_budget import estimate_tokens, truncate_to_tokens

logger = logging.getLogger(__name__)


@dataclass
class Section:
    """一个 prompt 分区。priority 越小越重要（0 = pinned）。"""

    name: str
    text: str = ""
    priority: int = 1
    keep_tail: bool = False
    min_tokens: int = 0


@dataclass
class FitResult:
    sections: Dict[str, str] = field(default_factory=dict)
    tokens_before: int = 0
    tokens_after: int = 0
    truncated: List[str] = field(default_factory=list)
    level: int = 0

    def get(self, name: str, default: str = "") -> str:
        return self.sections.get(name, default)

    def stats(self) -> Dict[str, Any]:
        return {
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
            "truncated": list(self.truncated),
            "level": self.level,
        }


class ContextGovernor:
    """按 token 预算裁剪多个 prompt 分区。"""

    def __init__(
        self,
        context_window: int = 8192,
        reserve_output: int = 4096,
        safety: float = 0.9,
    ):
        self.context_window = max(1024, int(context_window))
        self.reserve_output = max(0, int(reserve_output))
        self.safety = min(1.0, max(0.5, float(safety)))

    @property
    def budget_tokens(self) -> int:
        return max(
            512,
            int((self.context_window - self.reserve_output) * self.safety),
        )

    def fits(self, sections: List[Section], budget: Optional[int] = None) -> bool:
        total = sum(estimate_tokens(s.text) for s in sections)
        return total <= (budget if budget is not None else self.budget_tokens)

    def fit(
        self,
        sections: List[Section],
        budget: Optional[int] = None,
        level: int = 1,
    ) -> FitResult:
        """按优先级把各分区压进预算。

        - priority == 0 的分区视为 pinned：整段保留；只有在 pinned 自身超预算时
          才按顺序截断（并记录 truncated）。
        - 其余分区按"剩余预算 × 占比"分配，每个分区至少 min_tokens。
        """
        budget = budget if budget is not None else self.budget_tokens
        total_before = sum(estimate_tokens(s.text) for s in sections)
        result = FitResult(tokens_before=total_before, level=level)
        if total_before <= budget:
            result.sections = {s.name: s.text for s in sections}
            result.tokens_after = total_before
            return result

        pinned = [s for s in sections if s.priority <= 0]
        normal = [s for s in sections if s.priority > 0]

        used = 0
        # ── 1. pinned：整段保留，超预算则按顺序截断 ──
        for s in pinned:
            cost = estimate_tokens(s.text)
            remain = budget - used
            if cost <= remain:
                result.sections[s.name] = s.text
                used += cost
            else:
                result.sections[s.name] = truncate_to_tokens(
                    s.text, max(0, remain), keep_tail=s.keep_tail
                )
                result.truncated.append(s.name)
                used = budget
                logger.warning(
                    "[governor] pinned section %s truncated (%d > %d)",
                    s.name, cost, remain,
                )

        # ── 2. 普通分区：按体量占比分配剩余预算 ──
        remain = max(0, budget - used)
        normal_cost = {s.name: estimate_tokens(s.text) for s in normal}
        total_normal = sum(normal_cost.values()) or 1
        for s in normal:
            cost = normal_cost[s.name]
            if cost == 0:
                result.sections[s.name] = s.text
                continue
            alloc = int(remain * (cost / total_normal))
            alloc = max(alloc, min(s.min_tokens, cost))
            if cost <= alloc:
                result.sections[s.name] = s.text
            else:
                result.sections[s.name] = truncate_to_tokens(
                    s.text, alloc, keep_tail=s.keep_tail
                )
                result.truncated.append(s.name)

        result.tokens_after = sum(
            estimate_tokens(v) for v in result.sections.values()
        )
        return result


def render_feedback_pins(state: Any, max_items: int = 5) -> str:
    """渲染"反馈固定位"：压缩时永远保留的自反馈/约束信息。

    内容全部来自结构化 state（不是 history 文本），因此不受历史裁剪影响。
    """
    lines: List[str] = ["## 反馈与约束（压缩后仍保留，必须参考）"]

    goal = (getattr(state, "goal", "") or "").strip()
    if goal:
        lines.append(f"- 目标：{goal[:300]}")

    enums = getattr(state, "known_enums", None) or {}
    if enums:
        parts = []
        for name, vals in list(enums.items())[:3]:
            vals_str = ", ".join(f"'{v}'" for v in (vals or [])[:6])
            parts.append(f"{name}: [{vals_str}]")
        lines.append("- 合法枚举值：" + "；".join(parts))

    unavailable = getattr(state, "unavailable_tools", None) or {}
    if unavailable:
        parts = [f"{n}（{str(r)[:40]}）" for n, r in list(unavailable.items())[:4]]
        lines.append("- 不可用工具：" + "；".join(parts))

    failed = getattr(state, "failed_calls", None) or {}
    if failed:
        items = list(failed.items())[-max_items:]
        parts = [f"{k[0]} → {str(err)[:80]}" for k, err in items]
        lines.append("- 最近失败：" + "；".join(parts))

    insuff = getattr(state, "_recent_insufficient", None) or []
    if insuff:
        lines.append("- 已成功但不达标：" + ", ".join(insuff[:5]))

    verification = getattr(state, "verification_evidence", None)
    if isinstance(verification, dict):
        ok = bool(verification.get("success"))
        lines.append(
            f"- 验证证据：{verification.get('tool', '?')} → "
            f"{'通过' if ok else '未通过'}"
        )

    text = "\n".join(lines)
    return truncate_to_tokens(text, 700)


__all__ = [
    "Section",
    "FitResult",
    "ContextGovernor",
    "render_feedback_pins",
]
