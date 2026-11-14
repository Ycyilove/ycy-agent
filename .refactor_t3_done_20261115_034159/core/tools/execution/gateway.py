"""ExecutionGateway: unique execution entry. Plan A: approval orchestrated by Engine."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Protocol, TYPE_CHECKING

from core.contracts import (
    ToolIntent, ToolOutcome, ToolStatus,
    PolicyDecisionKind, ApprovalGrant, ApprovalCoordinator,
    PolicyEvaluator,
)

if TYPE_CHECKING:
    from core.contracts import RunContext

logger = logging.getLogger(__name__)


class ToolInvoker(Protocol):
    async def invoke(self, intent: ToolIntent, ctx: "RunContext") -> ToolOutcome: ...


def _render(outcome: ToolOutcome, available_tools=None) -> ToolOutcome:
    if outcome.rendered is not None:
        return outcome
    try:
        from tools.core.format import format_outcome
        text = format_outcome(outcome, available_tools=available_tools)
    except Exception:
        logger.exception("[gateway] render failed: %s", outcome.intent.name)
        text = None
    if text is None:
        return outcome
    return ToolOutcome(
        intent=outcome.intent,
        status=outcome.status,
        result=outcome.result,
        error=outcome.error,
        execution_time=outcome.execution_time,
        artifacts=outcome.artifacts,
        approval_id=outcome.approval_id,
        rendered=text,
    )


class ExecutionGateway:
    def __init__(
        self,
        policy: PolicyEvaluator,
        approvals: ApprovalCoordinator,
        invoker: ToolInvoker,
        step_timeout: float = 120.0,
        tool_names_provider=None,
    ):
        self._policy = policy
        self._approvals = approvals
        self._invoker = invoker
        self._timeout = step_timeout
        self._tool_names_provider = tool_names_provider
        self._cached_tool_names = None

    def _available_tool_names(self):
        if self._cached_tool_names is not None:
            return self._cached_tool_names
        if self._tool_names_provider is None:
            return None
        try:
            names = list(self._tool_names_provider())
        except Exception:
            logger.exception("[gateway] tool_names_provider failed")
            names = None
        self._cached_tool_names = names
        return names

    async def execute(
        self,
        intent: ToolIntent,
        ctx: "RunContext",
        grant: ApprovalGrant = None,
    ) -> ToolOutcome:
        start = time.time()
        try:
            decision = self._policy.evaluate(intent, ctx)
        except Exception as exc:
            logger.exception("[gateway] policy evaluate failed")
            return _render(ToolOutcome(
                intent, ToolStatus.FAILED,
                error=f"policy evaluate failed: {exc}",
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if decision.kind is PolicyDecisionKind.DENY:
            return _render(ToolOutcome(
                intent, ToolStatus.DENIED,
                error=decision.reason,
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if decision.kind is PolicyDecisionKind.ASK and grant is None:
            return _render(ToolOutcome(
                intent, ToolStatus.NEEDS_APPROVAL,
                error=decision.reason,
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if grant is not None:
            try:
                ok = await self._approvals.validate_grant(grant, intent, ctx)
            except Exception as exc:
                logger.exception("[gateway] validate_grant failed")
                return _render(ToolOutcome(
                    intent, ToolStatus.DENIED,
                    error=f"validate_grant failed: {exc}",
                    execution_time=time.time() - start,
                ), self._available_tool_names())
            if not ok:
                return _render(ToolOutcome(
                    intent, ToolStatus.DENIED,
                    error="approval grant mismatch (task/session/params)",
                    execution_time=time.time() - start,
                ), self._available_tool_names())

        try:
            outcome = await asyncio.wait_for(
                self._invoker.invoke(intent, ctx),
                timeout=self._timeout,
            )
        except asyncio.TimeoutError:
            return _render(ToolOutcome(
                intent, ToolStatus.TIMEOUT,
                error="tool timeout",
                execution_time=time.time() - start,
            ), self._available_tool_names())
        except Exception as exc:
            logger.exception("[gateway] invoker failed: %s", intent.name)
            return _render(ToolOutcome(
                intent, ToolStatus.FAILED,
                error=f"invoker failed: {exc}",
                execution_time=time.time() - start,
            ), self._available_tool_names())

        if outcome.execution_time <= 0:
            outcome = ToolOutcome(
                intent=outcome.intent,
                status=outcome.status,
                result=outcome.result,
                error=outcome.error,
                execution_time=time.time() - start,
                artifacts=outcome.artifacts,
                approval_id=outcome.approval_id,
                rendered=outcome.rendered,
            )
        return _render(outcome, self._available_tool_names())