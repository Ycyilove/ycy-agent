from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, List, Optional, Tuple

from .message import ChatMessage
from .ledger import WorkingLedger


class TaskStatus(str, Enum):
    RUNNING = "running"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Budget:
    max_steps: int = 15
    max_prompt_chars: int = 24000
    max_total_tokens: int = 0


@dataclass(frozen=True)
class FailureRecord:
    step_index: int
    tool_name: str
    error: str


@dataclass(frozen=True)
class PendingTool:
    approval_id: str
    intent: Any
    step_id: str = ""


@dataclass
class RunContext:
    task_id: str
    session_id: str
    mode: str
    messages: List[ChatMessage] = field(default_factory=list)
    workspace: Tuple[str, ...] = ()
    budget: Budget = field(default_factory=Budget)
    step_index: int = 0
    started_at: float = field(default_factory=time.time)
    pending: Optional[PendingTool] = None
    failures: List[FailureRecord] = field(default_factory=list)
    turn_id: str = "1"
    ledger: WorkingLedger = field(default_factory=WorkingLedger)
    # 最近一次工具执行结果（显式字段，供 verifier / 完成度审计读取）
    last_outcome: Any = field(default=None, repr=False, compare=False)

    def snapshot(self) -> dict:
        return {
            "_snapshot_version": 3,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "mode": self.mode,
            "messages": [
                {"role": m.role, "content": m.content,
                 "tool_calls": [
                     {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                     for tc in m.tool_calls
                 ],
                 "tool_call_id": m.tool_call_id, "name": m.name}
                for m in self.messages
            ],
            "workspace": list(self.workspace),
            "budget": {"max_steps": self.budget.max_steps,
                       "max_prompt_chars": self.budget.max_prompt_chars,
                       "max_total_tokens": self.budget.max_total_tokens},
            "step_index": self.step_index,
            "started_at": self.started_at,
            "turn_id": self.turn_id,
            "pending": (
                {"approval_id": self.pending.approval_id,
                 "step_id": self.pending.step_id,
                 "intent": {"call_id": self.pending.intent.call_id,
                            "name": self.pending.intent.name,
                            "params": dict(self.pending.intent.params),
                            "origin": self.pending.intent.origin}}
                if self.pending else None
            ),
            "failures": [
                {"step_index": f.step_index, "tool_name": f.tool_name, "error": f.error}
                for f in self.failures
            ],
            "ledger": self.ledger.to_dict(),
        }

    @classmethod
    def from_snapshot(cls, data: dict) -> "RunContext":
        from .message import ToolCall
        from .tool import ToolIntent
        msgs = []
        for m in data.get("messages", []):
            msgs.append(ChatMessage(
                role=m["role"], content=m.get("content", ""),
                tool_calls=tuple(
                    ToolCall(id=tc["id"], name=tc["name"], arguments=tc["arguments"])
                    for tc in m.get("tool_calls", [])
                ),
                tool_call_id=m.get("tool_call_id"),
                name=m.get("name"),
            ))
        pending = None
        p = data.get("pending")
        if p:
            pending = PendingTool(
                approval_id=p["approval_id"],
                step_id=p.get("step_id", ""),
                intent=ToolIntent(
                    call_id=p["intent"]["call_id"],
                    name=p["intent"]["name"],
                    params=p["intent"]["params"],
                    origin=p["intent"].get("origin", "builtin"),
                ),
            )
        b = data.get("budget", {})
        return cls(
            task_id=data["task_id"],
            session_id=data["session_id"],
            mode=data["mode"],
            messages=msgs,
            workspace=tuple(data.get("workspace", [])),
            budget=Budget(
                max_steps=b.get("max_steps", 15),
                max_prompt_chars=b.get("max_prompt_chars", 24000),
                max_total_tokens=b.get("max_total_tokens", 0),
            ),
            step_index=data.get("step_index", 0),
            started_at=data.get("started_at", time.time()),
            pending=pending,
            failures=[FailureRecord(**f) for f in data.get("failures", [])],
            turn_id=data.get("turn_id", "1"),
            ledger=WorkingLedger.from_dict(data.get("ledger")),
        )