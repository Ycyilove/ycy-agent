"""Gateway tests: table driven policy, approval short circuit, timeout."""
import asyncio
from core.contracts import (
    ToolIntent, ToolOutcome, ToolStatus, PolicyDecision, PolicyDecisionKind,
    ApprovalGrant, RunContext,
)
from core.tools.execution.gateway import ExecutionGateway


class FakePolicy:
    def __init__(self, kind): self.kind = kind
    def evaluate(self, intent, ctx):
        return PolicyDecision(kind=self.kind, reason="fake")

class FakeApprovals:
    def __init__(self, ok=True): self.ok = ok
    async def validate_grant(self, grant, intent, ctx): return self.ok

class FakeInvoker:
    def __init__(self, outcome): self.outcome = outcome
    async def invoke(self, intent, ctx): return self.outcome

def _ctx():
    return RunContext(task_id="t", session_id="s", mode="agent")

def test_deny_short_circuits():
    intent = ToolIntent(call_id="c", name="x", params={})
    gw = ExecutionGateway(FakePolicy(PolicyDecisionKind.DENY), FakeApprovals(), FakeInvoker(None))
    out = asyncio.run(gw.execute(intent, _ctx()))
    assert out.status is ToolStatus.DENIED

def test_ask_without_grant_returns_needs_approval():
    intent = ToolIntent(call_id="c", name="x", params={})
    gw = ExecutionGateway(FakePolicy(PolicyDecisionKind.ASK), FakeApprovals(), FakeInvoker(None))
    out = asyncio.run(gw.execute(intent, _ctx()))
    assert out.status is ToolStatus.NEEDS_APPROVAL

def test_ask_with_grant_invokes():
    intent = ToolIntent(call_id="c", name="x", params={})
    expected = ToolOutcome(intent=intent, status=ToolStatus.SUCCESS, result={"ok": 1})
    gw = ExecutionGateway(FakePolicy(PolicyDecisionKind.ASK), FakeApprovals(True), FakeInvoker(expected))
    grant = ApprovalGrant(approval_id="a", task_id="t", session_id="s",
                          tool_name="x", params_hash="h")
    out = asyncio.run(gw.execute(intent, _ctx(), grant=grant))
    assert out.status is ToolStatus.SUCCESS

def test_grant_validate_fail_denies():
    intent = ToolIntent(call_id="c", name="x", params={})
    gw = ExecutionGateway(FakePolicy(PolicyDecisionKind.ASK), FakeApprovals(False), FakeInvoker(None))
    grant = ApprovalGrant(approval_id="a", task_id="t", session_id="s",
                          tool_name="x", params_hash="h")
    out = asyncio.run(gw.execute(intent, _ctx(), grant=grant))
    assert out.status is ToolStatus.DENIED

def test_invoker_timeout():
    class SlowInvoker:
        async def invoke(self, intent, ctx):
            await asyncio.sleep(10)
            return None
    intent = ToolIntent(call_id="c", name="x", params={})
    gw = ExecutionGateway(FakePolicy(PolicyDecisionKind.ALLOW), FakeApprovals(),
                          SlowInvoker(), step_timeout=0.1)
    out = asyncio.run(gw.execute(intent, _ctx()))
    assert out.status is ToolStatus.TIMEOUT
