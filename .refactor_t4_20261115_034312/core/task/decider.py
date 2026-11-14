"""Decider: LLM call + message append + repeat guard."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any, Optional

from core.contracts import ChatMessage, RunContext, ToolCall
from infra.debug_log.llm import dump_llm_call

logger = logging.getLogger(__name__)


class Decider:
    def __init__(self, llm, tools_schema_provider=None):
        self._llm = llm
        self._tools_schema_provider = tools_schema_provider
        self._last_call_key = None
        self._same_call_count = 0

    def reset_repeat_guard(self) -> None:
        self._last_call_key = None
        self._same_call_count = 0

    def _tools_schema(self, ctx: RunContext) -> list:
        if self._tools_schema_provider is None:
            return []
        try:
            return self._tools_schema_provider(ctx)
        except Exception:
            logger.exception("[decider] tools_schema_provider failed")
            return []

    async def _generate_with_retry(self, prompt_msgs, tools_schema):
        is_rl = getattr(self._llm, "is_rate_limited", False)
        max_attempts = 5 if is_rl else 2
        base_delay = 4.0 if is_rl else 1.0
        last_exc = None
        from openai import RateLimitError
        for attempt in range(max_attempts):
            try:
                return await asyncio.to_thread(
                    self._llm.generate,
                    prompt_msgs,
                    tools=tools_schema or None,
                    tool_choice="auto",
                )
            except RateLimitError as exc:
                last_exc = exc
                if attempt == max_attempts - 1:
                    raise
                delay = base_delay * (2 ** attempt) + random.uniform(0, 1.0)
                delay = min(delay, 30.0)
                logger.warning(
                    "[decider] 429 rate limit (model=%s, is_rl=%s), retry %d/%d in %.1fs",
                    getattr(self._llm, "model", "?"), is_rl,
                    attempt + 1, max_attempts, delay,
                )
                await asyncio.sleep(delay)
        raise last_exc


    async def next(self, ctx: RunContext) -> dict:
        tools_schema = self._tools_schema(ctx)
        prompt_msgs = [m.to_openai() for m in ctx.messages]
        t0 = time.perf_counter()
        t0 = time.perf_counter()
        try:
            resp = await self._generate_with_retry(prompt_msgs, tools_schema)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.exception("[decider] llm failed (elapsed=%.1fms)", elapsed_ms)
            try:
                dump_llm_call(
                    kind="decide",
                    prompt=str(prompt_msgs),
                    error=str(exc),
                    duration_ms=elapsed_ms,
                )
            except Exception:
                logger.exception("[decider] dump_llm_call failed")
            raise

        elapsed_ms = (time.perf_counter() - t0) * 1000
        usage = resp.get("usage") if isinstance(resp, dict) else None
        logger.info(
            "[llm] decide model=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d elapsed=%.1fms",
            getattr(self._llm, "model", "?"),
            (usage or {}).get("prompt_tokens", 0),
            (usage or {}).get("completion_tokens", 0),
            (usage or {}).get("total_tokens", 0),
            elapsed_ms,
        )
        try:
            dump_llm_call(
                kind="decide",
                prompt=str(prompt_msgs),
                response=str(resp),
                model=getattr(self._llm, "model", None),
                duration_ms=elapsed_ms,
                extra={"usage": usage},
            )
        except Exception:
            logger.exception("[decider] dump_llm_call failed")

        msg = resp.get("message") if isinstance(resp, dict) else None
        if msg is None:
            return {"kind": "error", "stop_reason": "llm_no_message", "message": "empty response"}

        self._append_assistant(ctx, msg)
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""

        if not tool_calls:
            return {"kind": "answer", "content": content, "stop_reason": "llm_stop"}

        allowed = []
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                params = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                params = {}
            allowed.append({
                "call_id": tc.get("id") or "",
                "name": name,
                "params": params,
                "raw": tc,
            })
        return {"kind": "tool_calls", "tool_calls": allowed}

    def should_block_repeat(self, name: str, params: dict) -> bool:
        key = (name, json.dumps(params, sort_keys=True, default=str))
        if key == self._last_call_key:
            self._same_call_count += 1
            if self._same_call_count >= 2:
                return True
        else:
            self._last_call_key = key
            self._same_call_count = 1
        return False

    @staticmethod
    def _append_assistant(ctx: RunContext, msg: dict) -> None:
        tool_calls = tuple(
            ToolCall(
                id=tc.get("id", ""),
                name=(tc.get("function") or {}).get("name", ""),
                arguments=(tc.get("function") or {}).get("arguments", "{}"),
            )
            for tc in (msg.get("tool_calls") or ())
        )
        ctx.messages.append(ChatMessage(
            role="assistant",
            content=msg.get("content") or "",
            tool_calls=tool_calls,
        ))