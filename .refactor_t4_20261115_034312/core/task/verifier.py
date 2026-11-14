"""CompletionVerifier: pluggable artifact check."""
from __future__ import annotations

from typing import Optional

from core.contracts import RunContext, ToolOutcome


class NullVerifier:
    def check(self, ctx: RunContext, last: Optional[ToolOutcome]) -> tuple:
        return True, ""