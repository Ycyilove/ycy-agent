"""Event contracts. Pure data, SSE encoding lives in L1."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict


class Event:
    type: str = "event"

    def to_sse_dict(self) -> Dict[str, Any]:
        d = {"type": self.type}
        for k, v in self.__dict__.items():
            if k == "type":
                continue
            d[k] = v
        return d


@dataclass
class TaskStartedEvent(Event):
    type: str = "task"
    task_id: str = ""
    session_id: str = ""
    turn_id: str = ""


@dataclass
class StepEvent(Event):
    type: str = "step"
    step: dict = field(default_factory=dict)

    def to_sse_dict(self) -> Dict[str, Any]:
        return {"type": "step", "step": self.step}


@dataclass
class FileLogEvent(Event):
    type: str = "file_log"
    entry: dict = field(default_factory=dict)


@dataclass
class TrashEvent(Event):
    type: str = "trash"
    item: dict = field(default_factory=dict)


@dataclass
class ThinkingEvent(Event):
    type: str = "thinking"
    text: str = ""


@dataclass
class ToolStartEvent(Event):
    type: str = "tool_start"
    intent: Any = None


@dataclass
class ToolResultEvent(Event):
    type: str = "tool_result"
    outcome: Any = None


@dataclass
class ApprovalRequiredEvent(Event):
    type: str = "approval_required"
    approval_id: str = ""
    intent: Any = None


@dataclass
class AnswerEvent(Event):
    type: str = "answer"
    text: str = ""


@dataclass
class DoneEvent(Event):
    type: str = "done"
    task_status: str = "done"
    stop_reason: str = ""


@dataclass
class ErrorEvent(Event):
    type: str = "error"
    kind: str = "unknown"
    message: str = ""