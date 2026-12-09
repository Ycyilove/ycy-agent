"""WorkingLedger: 结构化工作记忆。

与 history（对话原文）解耦，专门承载"压缩上下文时绝不能丢"的关键事实：
    - constraints: 用户约束 / 任务目标
    - artifacts: 已成功产物（tool → 路径/摘要）
    - attempts: 工具尝试记录（tool, ok, error）
    - gaps: 未解决的缺口 / 失败原因
    - verification: 最近一次校验结论

设计参照 ContextGovernor 的 feedback pins：溢出时用 ledger 重建 prompt，
而不是把整段 history 替换成"已省略"（那会让 LLM 重复犯错）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from infra.token_budget import truncate_to_tokens


@dataclass
class WorkingLedger:
    goal: str = ""
    constraints: List[str] = field(default_factory=list)
    artifacts: List[str] = field(default_factory=list)
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)
    verification: Optional[Dict[str, Any]] = None
    history_summary: str = ""

    MAX_ITEMS = 20

    def add_constraint(self, text: str) -> None:
        if text and text not in self.constraints:
            self.constraints.append(text[:300])
            self.constraints = self.constraints[-self.MAX_ITEMS:]

    def add_artifact(self, text: str) -> None:
        if text and text not in self.artifacts:
            self.artifacts.append(text[:300])
            self.artifacts = self.artifacts[-self.MAX_ITEMS:]

    def record_attempt(self, tool: str, ok: bool, error: str = "") -> None:
        self.attempts.append({"tool": tool, "ok": bool(ok), "error": (error or "")[:200]})
        self.attempts = self.attempts[-self.MAX_ITEMS:]

    def add_gap(self, text: str) -> None:
        if text and text not in self.gaps:
            self.gaps.append(text[:300])
            self.gaps = self.gaps[-self.MAX_ITEMS:]

    def set_verification(self, passed: bool, reason: str = "") -> None:
        self.verification = {"passed": bool(passed), "reason": (reason or "")[:200]}

    def render(self, max_tokens: int = 700) -> str:
        """渲染为可注入 prompt 的固定位文本（受 token 预算约束）。"""
        lines: List[str] = ["## 工作记忆（压缩后仍保留，必须参考）"]
        if self.goal:
            lines.append(f"- 目标：{self.goal[:300]}")
        if self.constraints:
            lines.append("- 约束：" + "；".join(self.constraints[-5:]))
        if self.artifacts:
            lines.append("- 已完成/产物：" + "；".join(self.artifacts[-5:]))
        if self.attempts:
            recent = self.attempts[-5:]
            parts = [
                f"{a['tool']}→{'成功' if a.get('ok') else '失败'}"
                + (f"({a['error'][:40]})" if a.get("error") else "")
                for a in recent
            ]
            lines.append("- 最近尝试：" + "；".join(parts))
        if self.gaps:
            lines.append("- 待解决缺口：" + "；".join(self.gaps[-5:]))
        if self.verification:
            v = self.verification
            lines.append(
                "- 校验结论：" + ("通过" if v.get("passed") else "未通过")
                + (f"（{v['reason']}）" if v.get("reason") else "")
            )
        if self.history_summary:
            lines.append("- 早期历史摘要：" + self.history_summary[:400])
        text = "\n".join(lines)
        return truncate_to_tokens(text, max_tokens)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal,
            "constraints": list(self.constraints),
            "artifacts": list(self.artifacts),
            "attempts": [dict(a) for a in self.attempts],
            "gaps": list(self.gaps),
            "verification": dict(self.verification) if self.verification else None,
            "history_summary": self.history_summary,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "WorkingLedger":
        if not data:
            return cls()
        return cls(
            goal=data.get("goal", "") or "",
            constraints=list(data.get("constraints", []) or []),
            artifacts=list(data.get("artifacts", []) or []),
            attempts=[dict(a) for a in (data.get("attempts", []) or [])],
            gaps=list(data.get("gaps", []) or []),
            verification=dict(data["verification"]) if data.get("verification") else None,
            history_summary=data.get("history_summary", "") or "",
        )


__all__ = ["WorkingLedger"]
