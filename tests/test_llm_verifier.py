"""LLM 完成度审计回归测试。

覆盖：
    1. LLM 判定 passed=false → 拒绝（带理由）
    2. LLM 输出跨语言/带 ```json 包裹 → 正确解析
    3. 确定性兜底失败 → 直接拒绝，不调 LLM
    4. LLM 不可用/输出无法解析 → 回退确定性判定
    5. engine _handle_answer 走 check_async
"""
import asyncio

from core.contracts import (
    RunContext, ChatMessage, ToolIntent, ToolOutcome, ToolStatus, WorkingLedger,
)
from core.task.verifier import LLMCompletionVerifier, ArtifactVerifier


class _FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def generate(self, messages, **kwargs):
        self.calls += 1
        return {"message": {"role": "assistant", "content": self.reply}}


def _ctx(answer="已完成"):
    ctx = RunContext(
        task_id="t", session_id="s", mode="agent",
        messages=[
            ChatMessage(role="system", content="sys"),
            ChatMessage(role="user", content="帮我查一下天气"),
        ],
    )
    ctx.ledger = WorkingLedger(goal="查天气")
    return ctx


def _last():
    return ToolOutcome(
        ToolIntent(call_id="c", name="get_weather", params={}),
        ToolStatus.SUCCESS, result={"temp": 20}, rendered="20度",
    )


def test_llm_rejects():
    llm = _FakeLLM('{"passed": false, "reason": "没有给出具体天气"}')
    v = LLMCompletionVerifier(llm_provider=lambda: llm)
    ok, reason = asyncio.run(v.check_async(_ctx(), _last(), answer="搞定了"))
    assert ok is False
    assert "没有给出具体天气" in reason
    assert llm.calls == 1


def test_llm_json_fenced_and_cross_language():
    llm = _FakeLLM('```json\n{"passed": true, "reason": "提供了完整的天气数据"}\n```')
    v = LLMCompletionVerifier(llm_provider=lambda: llm)
    ok, reason = asyncio.run(v.check_async(_ctx(), _last(), answer="今天20度"))
    assert ok is True
    assert "天气数据" in reason


def test_deterministic_failure_short_circuits_llm():
    llm = _FakeLLM('{"passed": true, "reason": "ok"}')
    # 用一个必然失败的确定性 verifier
    class _Fail:
        def check(self, ctx, last):
            return False, "artifact 不存在"
    v = LLMCompletionVerifier(llm_provider=lambda: llm, deterministic=_Fail())
    ok, reason = asyncio.run(v.check_async(_ctx(), _last(), answer="done"))
    assert ok is False
    assert "artifact 不存在" in reason
    assert llm.calls == 0  # 硬事实失败不调 LLM


def test_unparsable_output_falls_back_to_deterministic():
    llm = _FakeLLM("I think the task is fine, no JSON here")
    v = LLMCompletionVerifier(llm_provider=lambda: llm)
    ok, reason = asyncio.run(v.check_async(_ctx(), _last(), answer="done"))
    assert ok is True  # deterministic 通过
    assert reason == ""


def test_no_llm_provider_disables_audit():
    v = LLMCompletionVerifier(llm_provider=None)
    ok, _ = asyncio.run(v.check_async(_ctx(), _last(), answer="done"))
    assert ok is True


def test_engine_uses_check_async():
    from core.task.engine import TaskEngine

    class _Verifier:
        def __init__(self):
            self.async_called = False
        def check(self, ctx, last):
            return True, "sync"
        async def check_async(self, ctx, last, answer=""):
            self.async_called = True
            return True, "async"

    class _D:
        def reset_repeat_guard(self): pass
        def should_block_repeat(self, *a): return False
        async def next(self, ctx):
            if not getattr(self, "done", False):
                self.done = True
                return {"kind": "answer", "content": "final answer", "stop_reason": "llm_stop"}
            return {"kind": "answer", "content": "final answer", "stop_reason": "llm_stop"}

    class _E:
        async def execute(self, *a, **k): pass
        def file_log_entry(self, *a): return None
        def trash_item(self, *a): return None
        def persist_file_log(self, *a): pass
        @staticmethod
        def resources_from_outcome(o): return []
    class _R:
        def record(self, *a): pass
        def persist_status(self, *a): pass
        def persist_snapshot(self, *a): pass

    v = _Verifier()
    eng = TaskEngine(decider=_D(), executor=_E(), recorder=_R(), verifier=v)
    events = asyncio.run(_collect(eng.run(_ctx())))
    assert v.async_called is True


async def _collect(aiter):
    out = []
    async for e in aiter:
        out.append(e)
    return out
