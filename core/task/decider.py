"""决策器：负责 LLM 调用、消息追加与重复调用防护。"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Any, Optional

from openai import APITimeoutError, APIError, RateLimitError

from core.contracts import ChatMessage, RunContext, ToolCall
from infra.debug_log.llm import dump_llm_call

logger = logging.getLogger(__name__)

# 429 退避默认值（可被 config 覆盖）：
# -硅基流动 Qwen3-8B 免费层是固定 TPM 配额，429 不返回 Retry-After 头；
#  "TPM limit reached" 必须等一个完整计费窗口，5s→10s→20s 的指数退避
#  在 60s 窗口内会连续撞墙（本轮日志已实证）。
_DEFAULT_TPM_WINDOW_SECONDS = 65.0
_DEFAULT_429_MAX_TOTAL_WAIT = 140.0
_MAX_RATE_LIMIT_ATTEMPTS = 4
# 网络超时重试：provider 注释说"重试统一由 Decider 处理"，但原实现只处理
# RateLimitError，APITimeoutError 直接冒泡（日志实证：48s→120s 超时无重试）。
# 超时重试次数保守设 2，退避短，避免叠加成分钟级等待。
_MAX_TIMEOUT_ATTEMPTS = 2
_TIMEOUT_RETRY_BASE_DELAY = 2.0
# 单次超时的总预算（秒）：超过则不再重试，避免雪崩
_TIMEOUT_TOTAL_BUDGET = 300.0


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

    @staticmethod
    def _rate_limit_delay(exc: RateLimitError, fallback: float) -> float:
        """从 429 响应头解析服务端建议的等待秒数。

        硅基流动/ OpenAI 兼容服务可能返回：
          - retry-after: 秒数或 HTTP 日期
          - x-ratelimit-reset-requests: 如 "6s" / "500ms"
          - x-ratelimit-reset-tokens:  如 "1m0s" / "60s"（TPM 限流常见）
        解析失败则返回 fallback（指数退避值）。
        """
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None) or {}
        # httpx.Headers 大小写不敏感，但Mock/普通 dict 不一定，手动归一化。
        hdr = {str(k).lower(): v for k, v in headers.items()}

        def _parse_seconds(raw) -> Optional[float]:
            if raw is None:
                return None
            text = str(raw).strip()
            if not text:
                return None
            # 纯数字秒
            try:
                return max(0.0, float(text))
            except ValueError:
                pass
            # Go duration 风格：1m0s / 30s / 500ms / 1h2m3s
            total = 0.0
            matched = False
            for value, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text, re.I):
                matched = True
                factor = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit.lower()]
                total += float(value) * factor
            if matched:
                return max(0.0, total)
            # HTTP-date
            try:
                from email.utils import parsedate_to_datetime
                dt = parsedate_to_datetime(text)
                if dt is not None:
                    from datetime import datetime, timezone
                    now = datetime.now(dt.tzinfo or timezone.utc)
                    return max(0.0, (dt - now).total_seconds())
            except Exception:
                pass
            return None

        for key in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
            parsed = _parse_seconds(hdr.get(key))
            if parsed is not None:
                return parsed
        return fallback

    @staticmethod
    def _is_tpm_limit(exc: RateLimitError) -> bool:
        """判断是否为 TPM（每分钟 token）限流。

        硅基流动的错误体形如 "TPM limit reached"；RPM 限流则是 "RPM limit"。
        TPM 是滑动窗口耗尽，短退避无效，必须等窗口刷新。
        """
        text = str(exc).lower()
        body = str(getattr(exc, "body", None) or "").lower()
        return "tpm" in text or "tpm" in body

    @staticmethod
    def _rate_limit_budget() -> tuple[float, float]:
        """读取 (TPM 窗口秒数, 429 总等待预算)，失败时用默认值。"""
        window = _DEFAULT_TPM_WINDOW_SECONDS
        cap = _DEFAULT_429_MAX_TOTAL_WAIT
        try:
            from core import ports
            cfg = ports.get_config()
            if cfg is not None:
                window = max(5.0, float(getattr(cfg, "LLM_TPM_WINDOW_SECONDS", 0) or window))
                cap = max(window + 5.0, float(getattr(cfg, "LLM_429_MAX_TOTAL_WAIT", 0) or cap))
        except Exception:
            pass
        return window, cap

    async def _generate_with_retry(self, prompt_msgs, tools_schema):
        is_rl = getattr(self._llm, "is_rate_limited", False)
        base_delay = 4.0 if is_rl else 1.0
        tpm_window, max_total_wait = self._rate_limit_budget()
        last_exc = None
        total_wait = 0.0
        started_at = time.time()
        timeout_retries = 0
        # 用更大的次数上限，429 与 timeout 各自用自己的计数器控制重试次数
        for attempt in range(max(_MAX_RATE_LIMIT_ATTEMPTS, _MAX_TIMEOUT_ATTEMPTS)):
            try:
                return await asyncio.to_thread(
                    self._llm.generate,
                    prompt_msgs,
                    tools=tools_schema or None,
                    tool_choice="auto",
                )
            except RateLimitError as exc:
                last_exc = exc
                if attempt == _MAX_RATE_LIMIT_ATTEMPTS - 1:
                    raise
                is_tpm = self._is_tpm_limit(exc)
                fallback = min(base_delay * (2 ** attempt), 30.0) + random.uniform(0, 1.0)
                server_hint = self._rate_limit_delay(exc, fallback)

                if is_tpm:
                    # TPM 限流：必须等一个完整计费窗口。指数退避（5/10/20/30s）
                    # 都在 60s 窗口内，会连续撞墙——这是上一版的实证 bug。
                    # 服务端给了更大的 reset 值就以它为准；否则用配置窗口。
                    delay = max(server_hint, tpm_window) + random.uniform(0, 1.0)
                    kind = "tpm-window"
                else:
                    # RPM / 其他限流：服务端建议优先，否则指数退避。
                    delay = server_hint + random.uniform(0, 1.0)
                    kind = "rpm-backoff"

                if total_wait + delay > max_total_wait:
                    logger.warning(
                        "[decider] 429 retry budget exhausted (waited=%.1fs, next=%.1fs, "
                        "cap=%.1fs, kind=%s). 账号级配额可能已被其它并发请求占满，aborting",
                        total_wait, delay, max_total_wait, kind,
                    )
                    raise
                total_wait += delay
                logger.warning(
                    "[decider] 429 rate limit (model=%s, kind=%s), retry %d/%d in %.1fs "
                    "(server_hint=%.1fs, tpm_window=%.1fs, waited=%.1fs/%.1fs). "
                    "若为 TPM 配额耗尽，请降低调用频率/错峰/升级配额",
                    getattr(self._llm, "model", "?"), kind,
                    attempt + 1, _MAX_RATE_LIMIT_ATTEMPTS, delay,
                    server_hint, tpm_window, total_wait, max_total_wait,
                )
                await asyncio.sleep(delay)

            except (APITimeoutError, TimeoutError) as exc:
                # 网络/读超时：provider 层 max_retries=0，这里补上有限重试。
                # 与 429 分开计数，避免把"配额等待预算"消耗在纯网络慢上。
                last_exc = exc
                if timeout_retries >= _MAX_TIMEOUT_ATTEMPTS - 1:
                    logger.error(
                        "[decider] LLM 超时，已重试 %d 次仍失败 (elapsed=%.1fs)。"
                        "模型=%s，建议降低 max_tokens / 检查网络或切换模型",
                        timeout_retries, time.time() - started_at,
                        getattr(self._llm, "model", "?"),
                    )
                    raise
                timeout_retries += 1
                delay = _TIMEOUT_RETRY_BASE_DELAY * timeout_retries + random.uniform(0, 1)
                if time.time() - started_at + delay > _TIMEOUT_TOTAL_BUDGET:
                    logger.error("[decider] 超时重试预算耗尽，aborting")
                    raise
                logger.warning(
                    "[decider] LLM 读超时 (elapsed=%.1fs)，retry %d/%d in %.1fs",
                    time.time() - started_at, timeout_retries,
                    _MAX_TIMEOUT_ATTEMPTS, delay,
                )
                await asyncio.sleep(delay)

        raise last_exc


    @staticmethod
    def _overflow_budget() -> int:
        """溢出重建后的 prompt token 预算。"""
        try:
            from core import ports
            cfg = ports.get_config()
            return max(1200, int(getattr(cfg, "LLM_PROMPT_BUDGET_TOKENS", 8000) or 8000))
        except Exception:
            return 8000

    def _rebuild_prompt_on_overflow(self, ctx: RunContext) -> list:
        """上下文溢出时，用结构化工作记忆 + 最近若干步重建 prompt。

        保留优先级：system → 工作记忆固定位 → 最近 N 条原文 → 当前诉求。
        不再把整段 history 替换成"已省略"（那会丢失失败原因/产物/缺口）。
        """
        from core.task.context_governor import ContextGovernor, Section
        from infra.token_budget import estimate_tokens

        budget = self._overflow_budget()
        gov = ContextGovernor(context_window=budget + 4096, reserve_output=4096)

        sections: list = []
        # system 消息固定保留（pinned）
        for m in ctx.messages:
            if getattr(m, "role", "") == "system":
                sections.append(Section(name=f"sys_{len(sections)}", text=m.content or "", priority=0))

        # 工作记忆固定位（pinned）：失败/产物/缺口/校验永不丢
        try:
            pins = ctx.ledger.render(max_tokens=700)
            if pins:
                sections.append(Section(name="ledger", text=pins, priority=0))
        except Exception:
            logger.exception("[decider] ledger.render failed on overflow")

        # 最近 N 条原文（普通分区，按预算裁剪，保留尾部）
        recent = [m for m in ctx.messages if getattr(m, "role", "") != "system"][-8:]
        recent_text = "\n".join(
            f"[{getattr(m, 'role', '')}] {(m.content or '')[:800]}" for m in recent
        )
        sections.append(Section(name="recent", text=recent_text, priority=1, keep_tail=True))

        fitted = gov.fit(sections, budget=budget, level=1)
        rebuilt: list = []
        for m in ctx.messages:
            if getattr(m, "role", "") == "system":
                rebuilt.append(m.to_openai())
        # 把固定位 + 最近原文合成一条 user 消息塞给 LLM
        combined = "\n\n".join(
            v for k, v in fitted.sections.items()
            if v and (k == "ledger" or k == "recent")
        )
        if combined:
            rebuilt.append({"role": "user", "content": combined})
        logger.warning(
            "[decider] rebuilt prompt on context overflow: %d→%d tokens, level=%s",
            fitted.tokens_before, fitted.tokens_after, fitted.level,
        )
        return rebuilt or [m.to_openai() for m in ctx.messages[-1:]]

    async def next(self, ctx: RunContext) -> dict:
        tools_schema = self._tools_schema(ctx)
        prompt_msgs = [m.to_openai() for m in ctx.messages]
        t0 = time.perf_counter()
        try:
            resp = await self._generate_with_retry(prompt_msgs, tools_schema)
        except Exception as exc:
            # ── 溢出恢复：用台账重建 prompt 后重试一次 ──
            from core.ports import ContextLengthExceeded
            if isinstance(exc, ContextLengthExceeded):
                logger.warning("[decider] context exceeded; rebuild via ledger and retry once")
                rebuilt = prompt_msgs
                try:
                    rebuilt = self._rebuild_prompt_on_overflow(ctx)
                    resp = await self._generate_with_retry(rebuilt, tools_schema)
                    prompt_msgs = rebuilt  # 后续日志/dump 用重建后的
                except Exception as exc2:
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    logger.exception("[decider] rebuilt retry still failed (%.1fms)", elapsed_ms)
                    try:
                        dump_llm_call(kind="decide", prompt=str(rebuilt), error=str(exc2),
                                      duration_ms=elapsed_ms)
                    except Exception:
                        pass
                    raise exc2
            else:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                # 429 是可预期的限流（重试已在 _generate_with_retry 打过 warning），
                # 不应再打完整 traceback 制造日志噪音；其余异常保留堆栈便于排查。
                if isinstance(exc, RateLimitError):
                    logger.warning(
                        "[decider] llm rate-limited after retries (elapsed=%.1fms): %s",
                        elapsed_ms, str(exc)[:200],
                    )
                else:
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