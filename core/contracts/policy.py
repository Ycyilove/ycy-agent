from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from .tool import ToolIntent
    from .run import RunContext


class PolicyDecisionKind(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(frozen=True)
class PolicyDecision:
    kind: PolicyDecisionKind
    reason: str = ""


class PolicyEvaluator(Protocol):
    def evaluate(self, intent: "ToolIntent", ctx: "RunContext") -> PolicyDecision: ...
