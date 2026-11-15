"""Contract tests: snapshot roundtrip, message serialization, event dict."""
import json
from core.contracts import (
    ChatMessage, ToolCall, RunContext, Budget, ToolIntent, ToolOutcome,
    ToolStatus, DoneEvent,
)


def test_chat_message_to_openai():
    msg = ChatMessage(role="assistant", content="", tool_calls=(
        ToolCall(id="c1", name="write_file", arguments='{"file_path":"a.txt"}'),
    ))
    d = msg.to_openai()
    assert d["role"] == "assistant"
    assert d["tool_calls"][0]["function"]["name"] == "write_file"


def test_run_context_snapshot_roundtrip():
    ctx = RunContext(
        task_id="t1", session_id="s1", mode="agent",
        messages=[ChatMessage(role="user", content="hi")],
        workspace=("/tmp",),
        budget=Budget(max_steps=5),
    )
    snap = ctx.snapshot()
    restored = RunContext.from_snapshot(json.loads(json.dumps(snap)))
    assert restored.task_id == "t1"
    assert restored.workspace == ("/tmp",)
    assert restored.budget.max_steps == 5
    assert restored.messages[0].content == "hi"


def test_run_context_pending_roundtrip():
    intent = ToolIntent(call_id="c1", name="delete_file", params={"file_path": "a"})
    from core.contracts.run import PendingTool
    ctx = RunContext(task_id="t", session_id="s", mode="agent",
                     pending=PendingTool(approval_id="a1", intent=intent))
    snap = ctx.snapshot()
    restored = RunContext.from_snapshot(json.loads(json.dumps(snap)))
    assert restored.pending.approval_id == "a1"
    assert restored.pending.intent.name == "delete_file"


def test_tool_outcome_success_property():
    intent = ToolIntent(call_id="c", name="x", params={})
    o = ToolOutcome(intent=intent, status=ToolStatus.SUCCESS)
    assert o.success is True
    o2 = ToolOutcome(intent=intent, status=ToolStatus.DENIED)
    assert o2.success is False


def test_event_to_sse_dict():
    e = DoneEvent(task_status="done", stop_reason="")
    d = e.to_sse_dict()
    assert d["type"] == "done"
    assert d["task_status"] == "done"
