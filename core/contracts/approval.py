from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .tool import ToolIntent
    from .run import RunContext


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    task_id: str
    session_id: str
    tool_name: str
    params_hash: str
    created_at: float
    expires_at: float
    decision: str = "pending"
    consumed: bool = False
    turn_id: Optional[int] = None

@dataclass(frozen=True)
class ApprovalGrant:
    approval_id: str
    task_id: str
    session_id: str
    tool_name: str
    params_hash: str


class ApprovalCoordinator(Protocol):
    async def request(self, intent: "ToolIntent", ctx: "RunContext") -> ApprovalRecord: ...
    async def decide(self, approval_id: str, session_id: str, action: str) -> bool: ...
    async def consume(self, approval_id: str, ctx: "RunContext") -> Optional[ApprovalGrant]: ...
    async def validate_grant(self, grant: ApprovalGrant, intent: "ToolIntent", ctx: "RunContext") -> bool: ...
