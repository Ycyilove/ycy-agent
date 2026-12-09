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


# ── 4. TPM 感知退避：必须等完整窗口，而非 5s 起步 ──────────────

def _make_tpm_error(message="429 TPM limit reached"):
    """构造 TPM 限流异常（硅基流动无 Retry-After 头）。"""
    import httpx
    request = httpx.Request("POST", "https://api.siliconflow.cn/v1/chat/completions")
    response = httpx.Response(429, headers={}, request=request)
    return RateLimitError(message, response=response, body=None)


def test_is_tpm_limit_detection():
    assert Decider._is_tpm_limit(_make_tpm_error()) is True
    rpm_error = _make_tpm_error("429 RPM limit reached")
    assert Decider._is_tpm_limit(rpm_error) is False


def test_tpm_retry_waits_full_window(monkeypatch):
    """TPM 限流时，首次退避必须 >= 配置的窗口（默认 65s），而非 5s。"""
    from unittest.mock import MagicMock
    import core.task.decider as decider_mod

    llm = MagicMock()
    llm.is_rate_limited = True
    llm.model = "Qwen/Qwen3-8B"

    calls = {"n": 0}

    def fake_generate(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_tpm_error()
        return {"message": {"role": "assistant", "content": "ok"}}

    llm.generate.side_effect = fake_generate

    sleeps = []
    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(decider_mod.asyncio, "sleep", fake_sleep)
    # 把窗口设小一点，便于断言：这里验证的是「取完整窗口」而非指数退避
    monkeypatch.setattr(
        Decider, "_rate_limit_budget",
        staticmethod(lambda: (65.0, 140.0)),
    )

    d = Decider(llm=llm)
    result = asyncio.run(d._generate_with_retry([{"role": "user", "content": "hi"}], []))

    assert result["message"]["content"] == "ok"
    assert len(sleeps) == 1
    # 关键：首次等待必须覆盖整个 TPM 窗口，而不是 5s 指数退避
    assert sleeps[0] >= 65.0, f"TPM 退避应覆盖完整窗口，实际 {sleeps[0]}s"
    assert sleeps[0] < 70.0, "不应超过窗口+抖动上限"


def test_tpm_retry_respects_larger_server_hint(monkeypatch):
    """服务端若给了更大的 reset 值，应以服务端为准。"""
    import httpx
    from unittest.mock import MagicMock
    import core.task.decider as decider_mod

    llm = MagicMock()
    llm.is_rate_limited = True
    llm.model = "Qwen/Qwen3-8B"

    calls = {"n": 0}
    def fake_generate(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            request = httpx.Request("POST", "https://api.siliconflow.cn/v1/chat/completions")
            response = httpx.Response(429, headers={"retry-after": "90"}, request=request)
            raise RateLimitError("429 TPM limit reached", response=response, body=None)
        return {"message": {"role": "assistant", "content": "ok"}}
    llm.generate.side_effect = fake_generate

    sleeps = []
    async def fake_sleep(seconds):
        sleeps.append(seconds)
    monkeypatch.setattr(decider_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(Decider, "_rate_limit_budget", staticmethod(lambda: (65.0, 200.0)))

    d = Decider(llm=llm)
    asyncio.run(d._generate_with_retry([{"role": "user", "content": "hi"}], []))

    assert sleeps[0] >= 90.0, f"应采用更大的服务端建议，实际 {sleeps[0]}s"


def test_rpm_retry_uses_exponential_backoff(monkeypatch):
    """非 TPM 限流（RPM）仍用指数退避，不会傻等一整分钟。"""
    from unittest.mock import MagicMock
    import core.task.decider as decider_mod

    llm = MagicMock()
    llm.is_rate_limited = True
    llm.model = "Qwen/Qwen3-8B"

    calls = {"n": 0}
    def fake_generate(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_tpm_error("429 RPM limit reached")
        return {"message": {"role": "assistant", "content": "ok"}}
    llm.generate.side_effect = fake_generate

    sleeps = []
    async def fake_sleep(seconds):
        sleeps.append(seconds)
    monkeypatch.setattr(decider_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(Decider, "_rate_limit_budget", staticmethod(lambda: (65.0, 140.0)))

    d = Decider(llm=llm)
    asyncio.run(d._generate_with_retry([{"role": "user", "content": "hi"}], []))

    assert sleeps[0] < 10.0, f"RPM 限流应快速退避，实际 {sleeps[0]}s"
