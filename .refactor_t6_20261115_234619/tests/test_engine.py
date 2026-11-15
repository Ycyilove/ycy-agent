"""TaskEngine tests: state machine with fake decider/executor."""
import asyncio

from core.contracts import (
    RunContext, ToolIntent, ToolOutcome, ToolStatus, ChatMessage,
)
from core.task.engine import TaskEngine


class FakeDecider:
    def __init__(self, decisions):
        self._decisions = list(decisions)
    def reset_repeat_guard(self):
        pass
    def should_block_repeat(self, name, params):
        return False
    async def next(self, ctx):
        if not self._decisions:
            return {"kind": "answer", "content": "done", "stop_reason": "llm_stop"}
        return self._decisions.pop(0)


class FakeExecutor:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
    async def execute(self, intent, ctx, grant=None):
        if not self._outcomes:
            return ToolOutcome(intent, ToolStatus.SUCCESS, result={"ok": 1}, rendered="ok")
        return self._outcomes.pop(0)
    async def request_approval(self, intent, ctx, step_id=""):
        return {"id": "aid-1", "sessionId": ctx.session_id, "taskId": ctx.task_id, "stepId": step_id}
    def file_log_entry(self, intent, outcome):
        return None
    def trash_item(self, intent, outcome):
        return None
    def persist_file_log(self, session_id, entry):
        pass
    @staticmethod
    def resources_from_outcome(outcome):
        return []


class FakeRecorder:
    def record(self, ctx, step):
        return step
    def persist_status(self, ctx, status):
        pass
    def persist_snapshot(self, ctx):
        pass


class NullVerifier:
    def check(self, ctx, last):
        return True, ""


def _ctx():
    return RunContext(
        task_id="t", session_id="s", mode="agent",
        messages=[ChatMessage(role="user", content="do it")],
    )


def _run(engine, ctx):
    async def _collect():
        out = []
        async for e in engine.run(ctx):
            out.append(e)
        return out
    return [e.to_sse_dict() for e in asyncio.run(_collect())]


def test_run_no_tools_returns_answer():
    decider = FakeDecider([{"kind": "answer", "content": "hello", "stop_reason": "llm_stop"}])
    eng = TaskEngine(
        decider=decider, executor=FakeExecutor([]),
        recorder=FakeRecorder(), verifier=NullVerifier(),
    )
    types = [e["type"] for e in _run(eng, _ctx())]
    assert "answer" in types
    assert "done" in types


def test_run_tool_then_answer():
    decider = FakeDecider([
        {"kind": "tool_calls", "tool_calls": [
            {"call_id": "c1", "name": "write_file", "params": {"file_path": "a.txt"}, "raw": {}},
        ]},
        {"kind": "answer", "content": "done", "stop_reason": "llm_stop"},
    ])
    executor = FakeExecutor([
        ToolOutcome(
            ToolIntent(call_id="c1", name="write_file", params={"file_path": "a.txt"}),
            ToolStatus.SUCCESS, result={"ok": 1}, rendered="ok",
        ),
    ])
    eng = TaskEngine(
        decider=decider, executor=executor,
        recorder=FakeRecorder(), verifier=NullVerifier(),
    )
    types = [e["type"] for e in _run(eng, _ctx())]
    assert "tool_start" in types
    assert "tool_result" in types
    assert "done" in types