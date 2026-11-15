from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Tuple


class ToolStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    DENIED = "denied"
    NEEDS_APPROVAL = "needs_approval"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class ToolIntent:
    call_id: str
    name: str
    params: Mapping[str, Any]
    origin: str = "builtin"


@dataclass(frozen=True)
class ToolOutcome:
    intent: ToolIntent
    status: ToolStatus
    result: Any = None
    error: Optional[str] = None
    execution_time: float = 0.0
    artifacts: Tuple[Any, ...] = ()
    approval_id: Optional[str] = None
    rendered: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.status is ToolStatus.SUCCESS