"""Tool call related dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class Artifact:
    path: str = ""
    size: int = 0
    mime: str = ""
    is_truncated: bool = False
    content_preview: str = ""

@dataclass
class ToolCallResult:
    tool_name: str
    success: bool
    result: Any = None
    error: str = None
    execution_time: float = 0.0
    parameters: Dict[str, Any] = field(default_factory=dict)
    artifacts: List[Artifact] = field(default_factory=list)
