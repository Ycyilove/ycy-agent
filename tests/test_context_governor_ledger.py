"""上下文治理 Phase 1 回归测试。

覆盖：
    1. WorkingLedger 记录 attempt/artifact/gap/verification + render 固定位
    2. WorkingLedger 随 RunContext snapshot v3 往返
    3. Decider 遇 ContextLengthExceeded 时用台账重建 prompt 并重试一次
    4. 重建失败/二次溢出 → 如实抛出
"""
import asyncio

from core.contracts import (
    RunContext, ChatMessage, WorkingLedger, FailureRecord,
)
from core.ports import ContextLengthExceeded
from core.task.decider import Decider


class _OverflowOnceLLM:
    """首次调用抛溢出，之后正常返回。"""

    def __init__(self):
        self.calls = []
        self.is_rate_limited = False
        self.model = "fake"

    def generate(self, prompt_msgs, tools=None, tool_choice=None):
        self.calls.append(prompt_msgs)
        if len(self.calls) == 1:
            raise ContextLengthExceeded("prompt too long")
        return {"message": {"role": "assistant", "content": "recovered"}}


class _AlwaysOverflowLLM:
    def __init__(self):
        self.is_rate_limited = False
        self.model = "fake"

    def generate(self, prompt_msgs, tools=None, tool_choice=None):
        raise ContextLengthExceeded("still too long")


def _ctx():
    ctx = RunContext(
        task_id="t", session_id="s", mode="agent",
        messages=[
            ChatMessage(role="system", content="You are an agent."),
            ChatMessage(role="user", content="帮我写一份报告"),
        ],
    )
    ctx.ledger.goal = "写报告"
    ctx.ledger.record_attempt("write_docx", False, "file not found")
    ctx.ledger.add_gap("目标文件缺失")
    ctx.ledger.add_artifact("read_file: 已读取模板")
    ctx.ledger.set_verification(False, "产物未落盘")
    return ctx


def test_ledger_render_contains_pins():
    text = _ctx().ledger.render()
    assert "工作记忆" in text
    assert "写报告" in text
    assert "write_docx" in text
    assert "失败" in text
    assert "目标文件缺失" in text
    assert "未通过" in text


def test_ledger_snapshot_v3_roundtrip():
    ctx = _ctx()
    snap = ctx.snapshot()
    assert snap["_snapshot_version"] == 3
    restored = RunContext.from_snapshot(snap)
    assert restored.ledger.goal == "写报告"
    assert len(restored.ledger.attempts) == 1
    assert restored.ledger.attempts[0]["tool"] == "write_docx"
    assert restored.ledger.verification["passed"] is False
    assert restored.ledger.artifacts


def test_ledger_snapshot_backward_compatible_without_ledger():
    ctx = _ctx()
    snap = ctx.snapshot()
    snap.pop("ledger")
    snap.pop("_snapshot_version")
    restored = RunContext.from_snapshot(snap)
    assert restored.ledger.goal == ""


def test_decider_rebuilds_on_overflow_and_recovers():
    llm = _OverflowOnceLLM()
    decider = Decider(llm)
    resp = asyncio.run(decider.next(_ctx()))
    assert resp["kind"] == "answer"
    assert resp["content"] == "recovered"
    assert len(llm.calls) == 2
    # 重建后的 prompt 必须含工作记忆固定位
    rebuilt = str(llm.calls[1])
    assert "工作记忆" in rebuilt
    assert "write_docx" in rebuilt
    assert "目标文件缺失" in rebuilt


def test_decider_raises_when_rebuild_still_overflows():
    decider = Decider(_AlwaysOverflowLLM())
    try:
        asyncio.run(decider.next(_ctx()))
        assert False, "should raise"
    except ContextLengthExceeded:
        pass
