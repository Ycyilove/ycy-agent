"""回归测试：
1. begin_turn 日志格式串与参数个数一致（修复 Logging error: TypeError）。
2. Decider 从 429 响应头解析服务端建议的退避秒数。
3. 429 重试耗尽后 engine 降级为 rate_limited 错误事件，而非崩溃/重复 traceback。
"""
from __future__ import annotations

import asyncio
import logging

import pytest
from openai import RateLimitError

from core.task.decider import Decider
from core.task.engine import TaskEngine
from core.contracts import RunContext, ChatMessage


# ── 1. 日志格式串 ──────────────────────────────────────────────

def test_begin_turn_log_no_format_error(caplog, tmp_path, monkeypatch):
    """begin_turn 的 info 日志必须能被 logging 正常渲染，不抛 TypeError。"""
    from infra.debug_log import llm as debug_llm

    monkeypatch.setenv("LLM_DEBUG_DUMP", "1")
    monkeypatch.setenv("LLM_DEBUG_DIR", str(tmp_path))
    debug_llm.reset_turn_counters()

    with caplog.at_level(logging.INFO, logger="infra.debug_log.llm"):
        ctx = debug_llm.begin_turn(
            session_id="s-1", task_id="t-1", question="查询内存占用",
        )

    assert ctx is not None
    # caplog 渲染 record.getMessage()，格式串不匹配会在此处抛错
    messages = [r.getMessage() for r in caplog.records]
    assert any("turn started" in m for m in messages)
    # 四个字段都应出现在日志里
    started = next(m for m in messages if "turn started" in m)
    assert "s-1" in started and "t-1" in started


# ── 2. 限流响应头解析 ──────────────────────────────────────────

def _rate_limit_error(headers: dict) -> RateLimitError:
    """构造一个带 response.headers 的 429 异常（langchain 抛出的类型）。"""
    import httpx

    request = httpx.Request("POST", "https://api.siliconflow.cn/v1/chat/completions")
    response = httpx.Response(429, headers=headers, request=request)
    return RateLimitError(
        "429 TPM limit reached",
        response=response,  # type: ignore[arg-type]
        body=None,
    )


@pytest.mark.parametrize("headers, expected", [
    ({"retry-after": "12"}, 12.0),
    ({"x-ratelimit-reset-tokens": "60s"}, 60.0),
    ({"x-ratelimit-reset-tokens": "1m0s"}, 60.0),
    ({"x-ratelimit-reset-requests": "500ms"}, 0.5),
    ({"Retry-After": "1m2s"}, 62.0),
    ({}, None),          # 无头 → 回退到 fallback
    ({"retry-after": "bad-value"}, None),
])
def test_rate_limit_delay_from_headers(headers, expected):
    d = Decider(llm=object())
    exc = _rate_limit_error(headers)
    fallback = 7.0
    got = d._rate_limit_delay(exc, fallback)
    if expected is None:
        assert got == fallback
    else:
        assert got == pytest.approx(expected)


# ── 3. 429 降级为结构化错误事件 ────────────────────────────────

def test_engine_decider_rate_limited_is_graceful():
    """decider 抛 429 时，engine 应返回 rate_limited 错误事件，不向外抛异常。"""
    from unittest.mock import MagicMock

    llm = MagicMock()
    llm.is_rate_limited = True
    d = Decider(llm=llm)

    async def raise_429(ctx):
        raise _rate_limit_error({"retry-after": "60"})

    d.next = raise_429  # type: ignore[method-assign]

    eng = TaskEngine(
        decider=d, executor=MagicMock(),
        recorder=MagicMock(), verifier=MagicMock(),
    )
    ctx = RunContext(
        task_id="t", session_id="s", mode="agent",
        messages=[ChatMessage(role="user", content="hi")],
    )

    events = asyncio.run(_collect(eng, ctx))
    done = [e for e in events if getattr(e, "stop_reason", None) == "rate_limited"]
    assert done, "应产生 stop_reason=rate_limited 的 DoneEvent"


async def _collect(engine, ctx):
    out = []
    async for e in engine.run(ctx):
        out.append(e)
    return out
